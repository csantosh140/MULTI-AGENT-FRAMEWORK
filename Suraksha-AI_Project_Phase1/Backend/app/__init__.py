
import os
import logging

from flask import Flask
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash

from app.config.settings import Config
from app.utils.helpers import json_response
from app.middleware.logger import setup_logger_middleware
from app.extensions import db, migrate


# --------------------------------------------------
# LOGGING CONFIGURATION
# --------------------------------------------------

def configure_logging(app):
    """Configure application logging for Render production."""

    level_name = app.config.get("LOG_LEVEL", "INFO")
    level = getattr(logging, str(level_name).upper(), logging.INFO)

    formatter = logging.Formatter(
        "[%(asctime)s] %(levelname)s in %(module)s: %(message)s"
    )

    app_logger = logging.getLogger("app")
    app_logger.setLevel(level)
    app_logger.propagate = False

    # Prevent duplicate handlers when the factory is called again.
    for handler in app_logger.handlers[:]:
        app_logger.removeHandler(handler)
        handler.close()

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.setLevel(level)

    app_logger.addHandler(console_handler)

    app.logger.handlers = app_logger.handlers
    app.logger.setLevel(level)

    app_logger.info("Application logging pipeline initialized successfully.")


# --------------------------------------------------
# BLUEPRINT REGISTRATION
# --------------------------------------------------

def register_blueprints(app):
    """Register all API route blueprints."""

    from app.routes.health import health_bp
    from app.routes.auth import auth_bp
    from app.routes.dashboard import dashboard_bp
    from app.routes.logs import logs_bp
    from app.routes.monitor import monitor_bp
    from app.routes.reports import reports_bp
    from app.routes.settings import settings_bp
    from app.routes.payload import payload_bp
    from app.routes.detection import detection_bp
    from app.routes.analytics import analytics_bp
    from app.routes.ml import ml_bp
    from app.routes.detection_hybrid import detection_hybrid_bp
    from app.routes.agents import agents_bp
    from app.routes.target import target_bp
    from app.routes.multi_threat import multi_threat_bp

    blueprints = [
        health_bp,
        auth_bp,
        dashboard_bp,
        logs_bp,
        monitor_bp,
        reports_bp,
        settings_bp,
        payload_bp,
        detection_bp,
        analytics_bp,
        ml_bp,
        detection_hybrid_bp,
        agents_bp,
        target_bp,
        multi_threat_bp,
    ]

    for blueprint in blueprints:
        app.register_blueprint(blueprint, url_prefix="/api")

    logging.getLogger("app").info(
        "All API blueprints registered successfully."
    )


# --------------------------------------------------
# ERROR HANDLERS
# --------------------------------------------------

def setup_error_handlers(app):
    """Register standardized JSON error handlers."""

    @app.errorhandler(Exception)
    def handle_exception(error):

        app_logger = logging.getLogger("app")

        if isinstance(error, HTTPException):
            app_logger.warning(
                "HTTP Exception: %s - %s",
                error.code,
                error.description
            )

            return json_response(
                success=False,
                message=error.description,
                status_code=error.code
            )

        app_logger.exception(
            "Unhandled application exception: %s",
            str(error)
        )

        return json_response(
            success=False,
            message="An unexpected server error occurred.",
            status_code=500
        )


# --------------------------------------------------
# JWT CONFIGURATION
# --------------------------------------------------

def setup_jwt(app):
    """Configure JWT authentication callbacks."""

    jwt = JWTManager(app)

    @jwt.expired_token_loader
    def expired_token_callback(jwt_header, jwt_payload):
        return json_response(
            success=False,
            message="The provided authorization credentials have expired.",
            status_code=401
        )

    @jwt.invalid_token_loader
    def invalid_token_callback(error_string):
        return json_response(
            success=False,
            message="Invalid authorization token.",
            status_code=401
        )

    @jwt.unauthorized_loader
    def missing_token_callback(error_string):
        return json_response(
            success=False,
            message="Authorization access token is missing.",
            status_code=401
        )

    return jwt


# --------------------------------------------------
# DATABASE INITIALIZATION
# --------------------------------------------------

def init_db(app):
    """Initialize database schema and default settings."""

    app_logger = logging.getLogger("app")

    migrations_dir = os.path.abspath(
        os.path.join(app.root_path, "..", "migrations")
    )

    with app.app_context():

        try:
            if os.path.isdir(migrations_dir):
                from flask_migrate import upgrade

                app_logger.info(
                    "Applying database migrations..."
                )

                upgrade(directory=migrations_dir)

            else:
                app_logger.warning(
                    "Migrations directory not found. "
                    "Creating database tables directly."
                )

                db.create_all()

            # Import models after initializing SQLAlchemy.
            from app.models import User, Settings
            from sqlalchemy import inspect, text

            # Ensure legacy SQLite databases have newer columns like dynamic_rules
            inspector = inspect(db.engine)
            if inspector.has_table("settings"):
                cols = [c["name"] for c in inspector.get_columns("settings")]
                if "dynamic_rules" not in cols:
                    db.session.execute(
                        text("ALTER TABLE settings ADD COLUMN dynamic_rules TEXT")
                    )
                    db.session.commit()
                    app_logger.info("Added missing 'dynamic_rules' column to settings table.")

            # Initialize default application settings.
            if not Settings.query.first():
                settings = Settings()
                db.session.add(settings)

                app_logger.info(
                    "Default application settings created."
                )

            # Create administrator only when credentials
            # have been explicitly configured in Render.
            admin_email = os.environ.get("ADMIN_EMAIL")
            admin_password = os.environ.get("ADMIN_PASSWORD")
            admin_name = os.environ.get(
                "ADMIN_NAME", "Admin Director"
            )

            if admin_email and admin_password:

                existing_admin = User.query.filter_by(
                    email=admin_email
                ).first()

                if not existing_admin:
                    admin = User(
                        name=admin_name,
                        email=admin_email,
                        password_hash=generate_password_hash(
                            admin_password
                        ),
                        role="Level-5 (Superuser)"
                    )

                    db.session.add(admin)

                    app_logger.info(
                        "Administrator account created."
                    )

            db.session.commit()

            app_logger.info(
                "Database initialization completed successfully."
            )

        except Exception:
            db.session.rollback()

            app_logger.exception(
                "Database initialization failed."
            )

            # Stop startup instead of serving a broken application.
            raise


# --------------------------------------------------
# MACHINE LEARNING INITIALIZATION
# --------------------------------------------------

def init_ml_models(app):
    """Initialize and retain ML prediction engine instances."""

    app_logger = logging.getLogger("app")

    with app.app_context():

        try:
            from app.ml.prediction.predict import MLPredictionEngine
            from ai.predictors.ensemble import SQLiEnsemblePredictor

            app_logger.info(
                "Loading ML Prediction Engine..."
            )

            prediction_engine = MLPredictionEngine()

            app_logger.info(
                "Loading SQLi Ensemble Predictor..."
            )

            sqli_predictor = SQLiEnsemblePredictor()

            # Retain instances for application use.
            app.extensions["ml_prediction_engine"] = (
                prediction_engine
            )

            app.extensions["sqli_ensemble_predictor"] = (
                sqli_predictor
            )

            app_logger.info(
                "All ML models initialized successfully."
            )

        except Exception:
            app_logger.exception(
                "ML model initialization failed."
            )

            raise


# --------------------------------------------------
# MULTI-AGENT INITIALIZATION
# --------------------------------------------------

def init_agents(app):
    """Initialize the multi-agent orchestrator."""

    app_logger = logging.getLogger("app")

    try:
        from agents.orchestrator.orchestrator import (
            OrchestratorAgent
        )

        app_logger.info(
            "Initializing Multi-Agent Orchestrator..."
        )

        orchestrator = OrchestratorAgent()

        orchestrator.initialize(app)

        # Retain orchestrator reference.
        app.extensions["orchestrator"] = orchestrator

        app_logger.info(
            "Multi-Agent Orchestrator initialized successfully."
        )

    except Exception:
        app_logger.exception(
            "Multi-Agent Orchestrator initialization failed."
        )

        raise


# --------------------------------------------------
# FLASK APPLICATION FACTORY
# --------------------------------------------------

def create_app(config_class=Config):
    """Create and configure the Suraksha-AI Flask application."""

    app = Flask(__name__)

    # Load application configuration.
    app.config.from_object(config_class)

    # Never run Flask debug mode in production.
    app.config["DEBUG"] = False
    app.config["TESTING"] = False

    # --------------------------------------------------
    # ROOT / HEALTH ENDPOINT
    # --------------------------------------------------

    @app.route("/", methods=["GET", "HEAD"])
    def home():
        return {
            "status": "success",
            "message": (
                "Suraksha-AI Multi-Agent Framework is running!"
            ),
            "version": "1.0"
        }, 200

    # --------------------------------------------------
    # EXTENSION INITIALIZATION
    # --------------------------------------------------

    CORS(
        app,
        resources={
            r"/api/*": {
                "origins": "*"
            }
        }
    )

    db.init_app(app)

    migrations_dir = os.path.abspath(
        os.path.join(app.root_path, "..", "migrations")
    )

    migrate.init_app(
        app,
        db,
        directory=migrations_dir
    )

    # --------------------------------------------------
    # CORE CONFIGURATION
    # --------------------------------------------------

    configure_logging(app)

    setup_jwt(app)

    setup_error_handlers(app)

    setup_logger_middleware(app)

    # Import all models so SQLAlchemy registers them.
    from app.models import (
        User,
        AttackLog,
        LiveRequest,
        ThreatAnalytics,
        Report,
        Payload,
        Settings
    )

    # Register API blueprints.
    register_blueprints(app)

    app_logger = logging.getLogger("app")

    # --------------------------------------------------
    # PRODUCTION SUBSYSTEM INITIALIZATION
    # --------------------------------------------------

    app_logger.info(
        "Starting Suraksha-AI production initialization..."
    )

    # Database initialization.
    init_db(app)

    # Machine learning initialization.
    init_ml_models(app)

    # Multi-agent framework initialization.
    init_agents(app)

    app_logger.info(
        "Suraksha-AI Flask application started successfully "
        "in PRODUCTION mode."
    )

    return app
