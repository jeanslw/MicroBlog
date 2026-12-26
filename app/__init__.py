"""Flask application factory: integrates SQLAlchemy / Migrate / Login / WTF / Babel / ProxyFix, registers error handlers and CLI commands."""

import logging
import os
import time
import traceback
from datetime import timedelta
from logging.handlers import RotatingFileHandler
from urllib.parse import parse_qsl, urlencode, urlsplit

from flask import Flask, Response, current_app, g, jsonify, render_template, request, session
from flask_babel import Babel, _
from flask_login import current_user
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from app.extensions import (
    csrf,
    db,
    external_url_for,
    fetch_global_context,
    log,
    login_manager,
)
from app.observability import (
    REQUEST_ID_HEADER,
    RequestIdFilter,
    begin_request_id,
    build_formatter,
    end_request_id,
    log_event,
    register_slow_sql,
)
from app.utils import configure_pillow, restore_isolated_marker_path
from config import APP_VERSION, get_config

_SENSITIVE_QUERY_KEYS = frozenset({"setup_token", "token", "password", "pwd", "secret"})


def _redacted_query(raw: str) -> str:
    """Redact sensitive values in query string by key name; return empty string on parse failure."""
    if not raw:
        return ""
    try:
        pairs = parse_qsl(raw, keep_blank_values=True)
    except ValueError:
        return ""
    return urlencode([(key, "<redacted>" if key.lower() in _SENSITIVE_QUERY_KEYS else value) for key, value in pairs])


def _redacted_path(path: str, endpoint: str | None) -> str:
    """Redact credentials in path by route."""
    if endpoint == "admin.reset" or path.startswith("/admin/reset/"):
        return "/admin/reset/<redacted>"
    return path


def _is_trusted_host(host: str | None) -> bool:
    """Check if request Host is in the whitelist (BLOG_TRUSTED_HOSTS); allow all when whitelist is empty, strip port before comparison."""
    if not host:
        return False
    host_only = host.split("]", 1)[0] + "]" if host.startswith("[") else host.split(":", 1)[0]
    trusted = current_app.config.get("HOST_WHITELIST") or []
    if not trusted:
        return True
    return host_only.lower() in trusted


def _setup_logging(app: Flask):
    """Configure unified logging: console + size-rotated file log (LOG_DIR/app.log)."""
    raw_level = str(app.config.get("LOG_LEVEL") or "auto").upper()
    bad_level = None
    if raw_level in ("", "AUTO"):
        level = logging.DEBUG if app.debug else logging.INFO
    else:
        parsed = getattr(logging, raw_level, None)
        if not isinstance(parsed, int):
            bad_level = raw_level
            parsed = logging.INFO
        level = parsed
    formatter = build_formatter(app.config.get("LOG_FORMAT", "auto"), debug=app.debug, testing=app.testing)
    req_filter = RequestIdFilter()

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(req_filter)
    stream_handler._blog_log_handler = True  # type: ignore[attr-defined]

    file_handler = None
    log_dir = app.config.get("LOG_DIR", "logs")
    try:
        os.makedirs(log_dir, exist_ok=True)
        file_handler = RotatingFileHandler(
            os.path.join(log_dir, "app.log"),
            maxBytes=int(app.config.get("LOG_MAX_BYTES", 10 * 1024 * 1024)),
            backupCount=int(app.config.get("LOG_BACKUP_COUNT", 5)),
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.addFilter(req_filter)
        file_handler._blog_log_handler = True  # type: ignore[attr-defined]
    except OSError:
        app.logger.warning("Log directory unavailable, file logging disabled: %s", log_dir, exc_info=True)

    def _configure(target: logging.Logger):
        for h in list(target.handlers):
            if type(h) is logging.StreamHandler and not getattr(h, "_blog_log_handler", False):
                target.removeHandler(h)
        if not any(getattr(h, "_blog_log_handler", False) for h in target.handlers):
            target.addHandler(stream_handler)
            if file_handler is not None:
                target.addHandler(file_handler)
        target.setLevel(level)

    _configure(app.logger)
    _configure(log)

    if bad_level:
        app.logger.warning(
            "Invalid BLOG_LOG_LEVEL value (%s), fell back to INFO; valid values: AUTO/DEBUG/INFO/WARNING/ERROR/CRITICAL",
            bad_level,
        )


def _select_locale():
    """Babel locale selector: prefer session['lang'], then Accept-Language, then default."""
    lang = session.get("lang")
    if lang in ("zh_CN", "en"):
        return lang
    best = request.accept_languages.best_match(["zh_CN", "en"])
    return best or "en"


babel = Babel()


def run_startup_schema_migrations(app) -> None:
    """Run pending schema migrations and set the maintenance flag when they remain incomplete."""
    from app.database import (
        SCHEMA_VERSION,
        get_schema_version,
        pending_schema_migrations,
        run_schema_migrations,
        schema_version_cmp,
    )

    try:
        current = get_schema_version()
    except Exception:
        current = None
    if current and schema_version_cmp(current, SCHEMA_VERSION) > 0:
        if app.config.get("ALLOW_SCHEMA_AHEAD"):
            app.logger.warning(
                "Database schema version (v%s) is higher than program version (v%s); "
                "BLOG_ALLOW_SCHEMA_AHEAD=true allowed startup; please upgrade the program or roll back the database as soon as possible",
                current,
                SCHEMA_VERSION,
            )
            return
        raise RuntimeError(
            f"Database schema version (v{current}) is higher than program version (v{SCHEMA_VERSION}): "
            "code has been downgraded. Old code lacks migration knowledge for new schema; continuing startup may corrupt data; "
            "please restore the matching program version, or roll back the database using a pre-upgrade backup. "
            "(For controlled scenarios such as rolling upgrade windows, temporarily set BLOG_ALLOW_SCHEMA_AHEAD=true to proceed)"
        )

    try:
        if app.config.get("AUTO_SCHEMA_MIGRATE", True):
            run_schema_migrations()
        # Unified recheck for both auto and manual modes: enter maintenance mode if pending migrations remain,
        # avoiding serving with a half-migrated schema (the gate will recheck per request and auto-release)
        pending = pending_schema_migrations(quiet=True)
        if pending:
            app.config["SCHEMA_UPGRADE_PENDING"] = True
            app.logger.warning(
                "Detected %d pending schema migrations, site entering maintenance mode; admin should log in and run migrations on the 'Migrate Database' page",
                len(pending),
            )
    except Exception as e:
        # Set flag on migration exception: serving with un-migrated schema is riskier than a maintenance page
        app.config["SCHEMA_UPGRADE_PENDING"] = True
        app.logger.error("Schema migration startup step failed, site entering maintenance mode: %s", e)


def create_app(config_name: str | None = None):
    """Create and initialize the Flask application."""
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    template_dir = os.path.join(root_dir, "templates")
    static_dir = os.path.join(root_dir, "static")

    app = Flask(
        __name__,
        template_folder=template_dir,
        static_folder=static_dir,
        instance_relative_config=False,
    )

    if config_name:
        from config import config_map

        app.config.from_object(config_map.get(config_name, config_map["default"]))
    else:
        app.config.from_object(get_config())

    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(
        seconds=int(app.config.get("PERMANENT_SESSION_LIFETIME", 60 * 60 * 24))
    )

    app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
        app.wsgi_app,
        x_for=app.config.get("PROXY_FIX_X_FOR", 0),
        x_proto=app.config.get("PROXY_FIX_X_PROTO", 0),
        x_host=app.config.get("PROXY_FIX_X_HOST", 0),
    )

    configure_pillow(app.config.get("PIL_MAX_IMAGE_PIXELS", 50_000_000))

    # Absolute URLs always use canonical domain; avoid templates building from request Host directly
    app.jinja_env.globals["external_url_for"] = external_url_for

    db.init_app(app)
    try:
        from flask_migrate import Migrate

        Migrate(app, db, directory=os.path.join(root_dir, "migrations"))
    except ImportError:
        log.warning("Flask-Migrate not installed, skipping migration support")

    login_manager.init_app(app)
    csrf.init_app(app)
    babel.init_app(app, locale_selector=_select_locale)

    from markupsafe import Markup

    from app.timeutil import to_utc_str

    @app.template_global()
    def local_time(value, force_browser=False):
        """Render a UTC time string as a <time> tag the frontend can convert."""
        utc = to_utc_str(value)
        if not utc:
            return Markup("")
        force = Markup(' data-force-browser="1"') if force_browser else ""
        return Markup('<time class="local-time" datetime="{}" data-utc="{}"{}>{}</time>').format(utc, utc, force, utc)

    # CSRFProtect only validates POST/PUT/DELETE/PATCH; GET static files and favicon are unaffected
    _setup_logging(app)

    with app.app_context():
        from app.database import (
            ensure_admin_exists,
            ensure_default_settings,
            init_db,
            wait_for_database,
        )
        from app.utils import migrate_legacy_upload_dirs

        register_slow_sql(db.engine, int(app.config.get("SLOW_QUERY_MS", 200)))

        wait_for_database()

        try:
            for msg in migrate_legacy_upload_dirs():
                app.logger.info(msg)
        except OSError:
            app.logger.warning("legacy upload directory migration failed", exc_info=True)

        # a light-migration failure enters maintenance mode; remaining steps are independent, one failure does not affect the others
        light_failures: list[str] = []
        try:
            light_failures = init_db()
        except Exception as e:
            light_failures = ["init_db"]
            app.logger.error("init_db failed: %s", e, exc_info=True)
        for _init_step in (ensure_default_settings, ensure_admin_exists):
            try:
                _init_step()
            except Exception as e:
                app.logger.warning("%s skipped: %s", _init_step.__name__, e)
        if light_failures:
            app.config["SCHEMA_UPGRADE_PENDING"] = True
            app.config["LIGHT_MIGRATE_FAILED"] = True
            app.logger.error("light migration failed (%s), site entering maintenance mode", ",".join(light_failures))
        else:
            app.config["LIGHT_MIGRATE_FAILED"] = False

        from app.settings import apply_runtime_settings

        apply_runtime_settings(app)
        run_startup_schema_migrations(app)

    @app.context_processor
    def global_vars():
        from app.timeutil import DEFAULT_TIMEZONE, in_timezone, utc_now, utc_now_str

        ctx = fetch_global_context()
        local_now = in_timezone(utc_now_str(), ctx.get("display_timezone", DEFAULT_TIMEZONE))
        ctx.update(
            {
                "now_year": local_now.year if local_now else utc_now().year,
                "current_lang": _select_locale(),
                "app_version": APP_VERSION,
            }
        )
        return ctx

    def _safe_error_page(code: int, message: str):
        """Render the error page; fall back to plain HTML if template rendering fails, to avoid a secondary error."""
        try:
            return render_template("error.html", code=code, message=message), code
        except Exception:
            return f"<h1>{code}</h1><p>{message}</p>", code

    @app.errorhandler(HTTPException)
    def http_error_handler(e):
        code = e.code or 500
        if request.path.startswith("/admin/upload") or request.is_json:
            return jsonify({"error": e.description}), code
        return _safe_error_page(code, e.description)

    @app.errorhandler(400)
    def bad_request(e):
        if request.is_json:
            return jsonify({"error": str(e.description or e)}), 400
        return _safe_error_page(400, str(e.description or e))

    @app.errorhandler(404)
    def not_found(e):
        if request.is_json:
            return jsonify({"error": "Not Found"}), 404
        return _safe_error_page(404, _("Page Not Found"))

    @app.errorhandler(Exception)
    def all_err_handler(e):
        log.error("unhandled exception: %s", e)
        log.error(traceback.format_exc())
        if app.debug:
            return traceback.format_exc(), 500
        if request.is_json:
            return jsonify({"error": "Internal Server Error"}), 500
        return _safe_error_page(500, _("Internal server error, please contact the administrator"))

    @app.before_request
    def _assign_request_id():
        begin_request_id()

    @app.before_request
    def _apply_runtime_settings():
        from app.settings import apply_runtime_settings

        if request.endpoint in ("static", "main.healthz"):
            return None
        try:
            apply_runtime_settings(app)
        except Exception:
            app.logger.debug("failed to read runtime settings", exc_info=True)
        return None

    @app.after_request
    def _echo_request_id(response):
        rid = getattr(g, "_request_id", None)
        if rid:
            response.headers[REQUEST_ID_HEADER] = rid
        return response

    @app.teardown_request
    def _reset_request_id(exc):
        end_request_id()

    @app.before_request
    def _validate_host():
        # allow static files and health probes; all other non-whitelisted Hosts return 400
        if request.endpoint in ("static", "main.healthz"):
            return None
        if not _is_trusted_host(request.host):
            app.logger.warning("rejected non-whitelisted Host request: %s (ip=%s)", request.host, request.remote_addr)
            return jsonify({"error": "Invalid Host header"}), 400

    # restore-isolation state survives cross-process restarts: the marker file is written by the background restore flow and cleared after a successful restore
    app.config["RESTORE_ISOLATED"] = os.path.isfile(restore_isolated_marker_path())

    # maintenance gate: while a migration is pending, route business requests to the 503 upgrade page; allow login / migration / static assets / health probes
    @app.before_request
    def _schema_upgrade_gate():
        if app.config.get("RESTORE_ISOLATED"):
            # restore isolation: block business requests while rollback is incomplete, allow login and backup-restore entry points
            if request.endpoint in (
                "static",
                "main.healthz",
                "main.uploaded_file",
                "admin.login",
                "admin.logout",
                "admin.backup",
                "admin.backup_restore",
            ):
                return None
            return Response(
                "<h1>503 Service Temporarily Unavailable</h1><p>Restore failed and rollback is incomplete; please log in to the admin panel and run the restore again.</p>",
                503,
                mimetype="text/html; charset=utf-8",
            )
        if not app.config.get("SCHEMA_UPGRADE_PENDING"):
            return None
        if request.endpoint in (
            "static",
            "main.healthz",
            "main.uploaded_file",
            "admin.login",
            "admin.logout",
            "admin.migrate_db",
        ):
            return None
        try:
            from app.database import (
                SCHEMA_VERSION,
                get_schema_version,
                pending_schema_migrations,
            )

            if app.config.get("LIGHT_MIGRATE_FAILED"):
                return Response(
                    "<h1>503 Service Temporarily Unavailable</h1><p>Database structure checks are not fully complete; "
                    "please log in to the admin panel and retry on the Migrate Database page.</p>",
                    503,
                    mimetype="text/html; charset=utf-8",
                )
            pending = pending_schema_migrations(quiet=True)
            if not pending:
                app.config["SCHEMA_UPGRADE_PENDING"] = False
                app.logger.info("database schema migration completed, maintenance mode automatically lifted")
                return None
            return (
                render_template(
                    "admin/upgrade_required.html",
                    db_version=get_schema_version() or "",
                    target_version=SCHEMA_VERSION,
                    pending=pending,
                ),
                503,
            )
        except Exception:
            return None

    @app.before_request
    def _start_request_timer():
        g._req_start = time.perf_counter()

    @app.after_request
    def _access_log(response):
        if request.endpoint in ("static", "main.healthz", "main.uploaded_file"):
            return response
        duration_ms = int((time.perf_counter() - getattr(g, "_req_start", time.perf_counter())) * 1000)
        query = _redacted_query(request.query_string.decode("utf-8", errors="replace"))[:500] or None
        path = _redacted_path(request.path, request.endpoint)
        fields = {
            "method": request.method,
            "path": path,
            "query": query,
            "status_code": response.status_code,
            "duration_ms": duration_ms,
            "ip": request.remote_addr,
            "user_id": getattr(current_user, "id", None),
            "user_agent": str(request.user_agent)[:300] or None,
        }
        if response.status_code >= 500:
            level = logging.ERROR
        elif response.status_code >= 400 or duration_ms >= int(app.config.get("SLOW_REQUEST_MS", 500)):
            level = logging.WARNING
        else:
            level = logging.INFO
        log_event(app.logger, level, "http_request", **fields)
        return response

    # hotlink protection: allow empty Referer, same-origin, and whitelisted sites; all others return 403
    @app.before_request
    def _protect_hotlink():
        prefixes = app.config.get("HOTLINK_PROTECTED_PREFIXES") or ()
        if request.method not in ("GET", "HEAD") or not request.path.startswith(prefixes):
            return None
        referer = request.referrer
        if not referer:
            return None
        try:
            ref_host = urlsplit(referer).netloc
        except ValueError:
            return None
        if not ref_host:
            return None
        allowed = {request.host.lower().split(":", 1)[0]}
        allowed |= {h.split(":", 1)[0] for h in (app.config.get("HOST_WHITELIST") or [])}
        if ref_host.lower().split(":", 1)[0] in allowed:
            return None
        app.logger.warning("rejected external hotlink: %s -> %s (ip=%s)", referer, request.path, request.remote_addr)
        return jsonify({"error": "Hotlink denied"}), 403

    @app.after_request
    def _security_headers(response):
        response.headers["Content-Security-Policy"] = app.config.get("CSP_POLICY", "")
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if request.is_secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.endpoint in ("static", "main.uploaded_file") and response.status_code == 200:
            max_age = int(app.config.get("SEND_FILE_MAX_AGE_DEFAULT") or 0)
            if max_age > 0:
                response.headers["Cache-Control"] = f"public, max-age={max_age}, immutable"
        return response

    from app.admin import admin_bp
    from app.banner import banner_bp
    from app.blog import blog_bp
    from app.comment import comment_bp
    from app.main import main_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(blog_bp)
    app.register_blueprint(comment_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(banner_bp, url_prefix="/banner")

    register_cli(app)

    return app


def register_cli(app: Flask):
    """Register flask commands: init-db / create-admin"""
    import click
    from flask.cli import with_appcontext

    @app.cli.command("init-db")
    @with_appcontext
    def init_db_cmd():
        """Create all database tables (idempotent)"""
        from app.database import (
            ensure_admin_exists,
            ensure_default_settings,
            init_db,
            run_schema_migrations,
        )

        failures = init_db()
        run_schema_migrations()
        ensure_default_settings()
        ensure_admin_exists()
        if failures:
            click.echo(f"Initialized database with migration failures: {', '.join(failures)}")
        else:
            click.echo("Initialized database, applied schema migrations and ensured admin/settings tables.")

    @app.cli.command("create-admin")
    @click.option("--username", prompt=True)
    @click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
    @with_appcontext
    def create_admin_cmd(username, password):
        """Create an admin account"""
        from werkzeug.security import generate_password_hash

        from app.models import Admin

        if db.session.scalar(db.select(Admin).filter_by(username=username)):
            click.echo(f"Admin '{username}' already exists.")
            return
        db.session.add(Admin(username=username, password=generate_password_hash(password)))
        db.session.commit()
        click.echo(f"Created admin: {username}")
