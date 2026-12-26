"""Admin blueprint -- login, change password, site settings, image upload."""

import contextlib
import hmac
import os
import re
import signal
import subprocess
import threading
import time
import zipfile
from functools import partial
from pathlib import Path

from flask import (
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_babel import _
from flask_login import current_user, login_required, login_user, logout_user
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from PIL import Image, UnidentifiedImageError
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import safe_join

from app.admin import admin_bp
from app.crypto import encrypt_secret
from app.database import (
    SCHEMA_VERSION,
    get_or_create_about_profile,
    get_or_create_site_setting,
    get_or_create_system_setting,
    init_db,
    pending_schema_migrations,
    run_schema_migrations,
    schema_version_cmp,
    sync_schema_version,
)
from app.extensions import (
    LOGIN_FAIL_LOCK_THRESHOLD,
    admin_required,
    check_login_lock,
    clear_login_fail,
    db,
    external_url_for,
    flash_form_errors,
    get_client_ip,
    log,
    rate_limit,
    record_login_fail,
    record_login_history,
    safe_redirect_path,
)
from app.forms import (
    AboutForm,
    ChangePwdForm,
    ForgotForm,
    LoginForm,
    ResetForm,
    SetupForm,
    SiteSettingForm,
    SystemSettingForm,
    UploadImageForm,
)
from app.mail import MailError, send_mail
from app.models import Admin, LoginHistory, SchemaVersion
from app.settings import DEFAULT_RUNTIME_VALUES, apply_runtime_settings
from app.timeutil import backup_stamp, from_epoch
from app.utils import (
    ImageProcessError,
    build_safe_filename,
    process_and_resize_logo,
    process_and_save_image,
    project_root,
    remove_uploaded_file,
    restore_isolated_marker_path,
    upload_dir,
)


@admin_bp.before_request
def _require_setup():
    """When no admin exists, redirect everything except the setup page/static assets to the first-install wizard."""
    if request.endpoint in ("admin.setup", "admin.static"):
        return None
    try:
        count = db.session.scalar(db.select(db.func.count(Admin.id)))
    except Exception:
        try:
            from sqlalchemy import inspect as sa_inspect

            if sa_inspect(db.engine).has_table(Admin.__tablename__):
                return None
        except Exception:
            return None
        count = 0
    if not count:
        return redirect(url_for("admin.setup"))


@admin_bp.route("/login", methods=["GET", "POST"])
@rate_limit("login", limit=20, window_seconds=300)
def login():
    if current_user.is_authenticated:
        return redirect(url_for("admin.panel"))

    form = LoginForm()
    if form.validate_on_submit():
        ip = get_client_ip()
        username = form.username.data.strip()
        password = form.password.data

        locked, remain = check_login_lock(ip, username)
        if locked:
            record_login_history(username, ip, False)
            flash(_("Too many failed login attempts, please try again in %(sec)s seconds", sec=remain), "danger")
            return render_template("admin/login.html", form=form), 429

        admin = db.session.scalar(db.select(Admin).filter_by(username=username))
        if admin and check_password_hash(admin.password, password):
            login_user(admin, remember=False)
            session.permanent = True
            clear_login_fail(ip, username)
            record_login_history(username, ip, True)
            flash(_("Login successful"), "success")
            next_url = safe_redirect_path(request.args.get("next")) or url_for("admin.panel")
            return redirect(next_url)

        fails = record_login_fail(ip, username)
        record_login_history(username, ip, False)
        if fails >= LOGIN_FAIL_LOCK_THRESHOLD:
            flash(_("Too many failed login attempts, please try again in 5 minutes"), "danger")
        else:
            flash(_("Invalid username or password (%(n)s attempts remaining)", n=5 - fails), "danger")

    return render_template("admin/login.html", form=form)


@admin_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    session.clear()
    flash(_("You have been logged out"), "info")
    return redirect(url_for("blog.index"))


@admin_bp.route("/panel", methods=["GET", "POST"])
@admin_required
def panel():
    """Admin dashboard home: left menu + site settings shown by default, easy to extend later"""
    return _site_setting_view("admin/panel.html")


@admin_bp.route("/change_pwd", methods=["GET", "POST"])
@admin_required
def change_pwd():
    form = ChangePwdForm()
    if form.validate_on_submit():
        if not check_password_hash(current_user.password, form.old_pwd.data):
            flash(_("Original password is incorrect"), "danger")
            return render_template("admin/change_pwd.html", form=form)
        current_user.password = generate_password_hash(form.new_pwd.data)
        # bump the version number: invalidates reset links issued before the password change (block this bypass path in addition to old sessions)
        current_user.token_version += 1
        db.session.commit()
        logout_user()
        session.clear()
        flash(_("Password changed successfully, please log in again"), "success")
        return redirect(url_for("admin.login"))
    return render_template("admin/change_pwd.html", form=form)


@admin_bp.route("/site_setting", methods=["GET", "POST"])
@admin_required
def site_setting():
    return _site_setting_view("admin/site_setting.html")


@admin_bp.route("/about_setting", methods=["GET", "POST"])
@admin_required
def about_setting():
    """About-me edit page: avatar/email/GitHub/homepage/bio, stored in the about_profile table"""
    about = get_or_create_about_profile()
    form = AboutForm()
    if request.method == "GET" and about.about_avatar and about.about_avatar.startswith(("http://", "https://")):
        form.avatar_url.data = about.about_avatar
    if form.validate_on_submit():
        old_avatar = about.about_avatar
        avatar_file = form.avatar_upload.data
        if avatar_file and avatar_file.filename:
            avatar_file.stream.seek(0)
            try:
                ext = avatar_file.filename.rsplit(".", 1)[1].lower()
                final_name = build_safe_filename(
                    avatar_file.filename,
                    base_name_max_len=current_app.config.get("UPLOAD_BASE_NAME_LEN", 50),
                )
                save_path = os.path.join(upload_dir("image", "avatar"), final_name)
                process_and_resize_logo(avatar_file.stream, save_path, ext, max_edge=512)
                about.about_avatar = url_for("main.uploaded_file", category="image", filename=f"avatar/{final_name}")
            except Exception:
                log.error("avatar upload failed", exc_info=True)
                flash(_("Avatar upload failed, please try again"), "danger")
                return render_template("admin/about_setting.html", form=form, about=about)
        elif form.avatar_url.data and form.avatar_url.data.strip():
            about.about_avatar = form.avatar_url.data.strip()
        elif form.avatar_clear.data:
            about.about_avatar = ""
        about.about_bio = (form.about_bio.data or "").strip()
        about.about_email = (form.about_email.data or "").strip().lower()
        about.about_github = (form.about_github.data or "").strip()
        about.about_homepage = (form.about_homepage.data or "").strip()
        about.about_nickname = (form.about_nickname.data or "").strip()
        db.session.commit()
        if old_avatar and old_avatar != about.about_avatar:
            remove_uploaded_file(old_avatar)
        flash(_("About Me settings saved"), "success")
        return redirect(url_for("admin.about_setting"))
    return render_template("admin/about_setting.html", form=form, about=about)


def _site_setting_view(template):
    """Shared view for site settings: used by both the panel home and the standalone site-settings page"""
    site = get_or_create_site_setting()
    form = SiteSettingForm(obj=site)
    if form.validate_on_submit():
        site.site_name = form.site_name.data.strip()
        old_bg_custom = site.bg_custom
        old_logo = site.logo_path
        bg_style = form.bg_style.data or "bg1"
        if bg_style == "custom":
            upload = form.bg_upload.data
            if upload and upload.filename:
                upload.stream.seek(0)
                try:
                    ext = upload.filename.rsplit(".", 1)[1].lower()
                    final_name = build_safe_filename(
                        upload.filename,
                        base_name_max_len=current_app.config.get("UPLOAD_BASE_NAME_LEN", 50),
                    )
                    save_path = os.path.join(upload_dir("image", "backgrounds"), final_name)
                    process_and_save_image(upload.stream, save_path, ext, max_width=1920, quality=90)
                    site.bg_custom = url_for(
                        "main.uploaded_file", category="image", filename=f"backgrounds/{final_name}"
                    )
                    site.bg_style = "custom"
                except ImageProcessError as e:
                    flash(e.user_message, "danger")
                    return render_template(template, form=form, site=site)
                except Exception:
                    log.error("background image upload failed", exc_info=True)
                    flash(_("Background image upload failed, please retry"), "danger")
                    return render_template(template, form=form, site=site)
            elif form.bg_custom.data and form.bg_custom.data.strip():
                site.bg_custom = form.bg_custom.data.strip()
                site.bg_style = "custom"
            else:
                site.bg_custom = ""
                site.bg_style = "bg1"
        else:
            site.bg_custom = ""
            site.bg_style = bg_style
        logo = form.logo_upload.data
        if logo and logo.filename:
            logo.stream.seek(0)
            try:
                ext = logo.filename.rsplit(".", 1)[1].lower()
                final_name = build_safe_filename(
                    logo.filename,
                    base_name_max_len=current_app.config.get("UPLOAD_BASE_NAME_LEN", 50),
                )
                save_path = os.path.join(upload_dir("image", "logo"), final_name)
                process_and_resize_logo(
                    logo.stream,
                    save_path,
                    ext,
                    max_edge=current_app.config.get("LOGO_MAX_EDGE", 400),
                )
                site.logo_path = url_for("main.uploaded_file", category="image", filename=f"logo/{final_name}")
            except Exception:
                log.error("Logo upload failed", exc_info=True)
                flash(_("Logo upload failed, please retry"), "danger")
                return render_template(template, form=form, site=site)
        site.comments_enabled = bool(form.comments_enabled.data)
        site.rss_enabled = bool(form.rss_enabled.data)
        site.atom_enabled = bool(form.atom_enabled.data)
        site.sidebar_style = form.sidebar_style.data if form.sidebar_style.data in ("book", "classic") else "book"
        db.session.commit()
        if old_bg_custom and old_bg_custom != site.bg_custom:
            remove_uploaded_file(old_bg_custom)
        if old_logo and old_logo != site.logo_path:
            remove_uploaded_file(old_logo)
        flash(_("Site settings saved"), "success")
        return redirect(url_for("admin.site_setting"))
    # the form template shared by the panel and the standalone settings page does not render form.errors, so validation failures must be shown explicitly
    if request.method == "POST":
        flash_form_errors(form)
    return render_template(template, form=form, site=site)


@admin_bp.route("/upload", methods=["POST"])
@admin_required
def upload_image():
    """Accept an image uploaded by the editor, auto-compress/resize it, and return JSON {url} or {error}"""
    form = UploadImageForm()
    if not form.validate_on_submit():
        for _, errs in form.errors.items():
            for err in errs:
                return jsonify({"error": err}), 400

    img = form.image.data
    try:
        ext = img.filename.rsplit(".", 1)[1].lower()
    except (IndexError, AttributeError):
        return jsonify({"error": _("Filename is missing its extension")}), 400

    final_name = build_safe_filename(
        img.filename,
        base_name_max_len=current_app.config.get("UPLOAD_BASE_NAME_LEN", 100),
    )
    save_dir = upload_dir("image")
    save_path = os.path.join(save_dir, final_name)

    # the FileSize validator has read the stream; reset to the start so PIL can still recognize it
    img.stream.seek(0)
    try:
        process_and_save_image(
            img.stream,
            save_path,
            ext,
            max_width=current_app.config.get("UPLOAD_MAX_WIDTH", 1200),
            gif_max_frames=current_app.config.get("GIF_MAX_FRAMES", 200),
            gif_max_frame_height=current_app.config.get("GIF_MAX_FRAME_HEIGHT", 10000),
            gif_max_total_pixels=current_app.config.get("GIF_MAX_TOTAL_PIXELS", 120_000_000),
        )
    except ImageProcessError as e:
        log.warning("GIF upload rejected: %s", e)
        return jsonify({"error": e.user_message}), 400
    except Exception as e:
        # an invalid image itself (unrecognized/corrupted/above pixel limit) is a client error, return 400;
        # only others (disk write failure, etc.) are server faults, return 500
        if isinstance(e, (UnidentifiedImageError, ValueError, Image.DecompressionBombError)):
            log.warning("invalid image upload: %s", e)
            return jsonify({"error": _("Unrecognized image file")}), 400
        log.error("image processing failed: %s", e, exc_info=True)
        return jsonify({"error": _("Image processing failed, please try again")}), 500

    return jsonify({"url": f"/uploads/image/{final_name}"}), 200


_SETUP_LOCK_NAME = "microblog_setup"


def _setup_access_denied():
    """Production web-install admission check; returns None when allowed, redirects to a tokenized URL when no token is present, and returns a 403 info page otherwise."""
    if not current_app.config.get("IS_PRODUCTION"):
        return None
    expected = current_app.config.get("SETUP_TOKEN", "")
    if expected:
        provided = request.values.get("setup_token", "")
        if not provided:
            return redirect(url_for("admin.setup", setup_token=expected))
        # compare after encoding: compare_digest raises TypeError on str containing non-ASCII
        if hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
            return None
        message = _("Invalid setup link: include the setup token in the URL (BLOG_SETUP_TOKEN)")
    else:
        message = _(
            "Web setup is disabled in production. Create an administrator with flask create-admin, or configure BLOG_SETUP_TOKEN and visit /admin/setup?setup_token=<value>"
        )
    return Response(f"<h1>403</h1><p>{message}</p>", 403, mimetype="text/html; charset=utf-8")


@admin_bp.route("/setup", methods=["GET", "POST"])
def setup():
    """First-install wizard: only available when the admin table is empty or missing; creates the first admin account; requires an init token in production."""
    denied = _setup_access_denied()
    if denied is not None:
        return denied
    db.create_all()
    count = db.session.scalar(db.select(db.func.count(Admin.id))) or 0
    if count > 0:
        return redirect(url_for("admin.login"))
    form = SetupForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        if db.session.scalar(db.select(Admin).filter_by(username=username)):
            flash(_("This account already exists"), "danger")
            return render_template("admin/setup.html", form=form)
        lock_conn = None
        try:
            if db.engine.dialect.name == "mysql":
                lock_conn = db.engine.connect()
                got = lock_conn.execute(db.text("SELECT GET_LOCK(:name, 10)"), {"name": _SETUP_LOCK_NAME}).scalar()
                if not got:
                    flash(_("A setup process is already running; please try again later"), "warning")
                    return render_template("admin/setup.html", form=form)
            else:
                # hold the SQLite write lock so concurrent requests block until this transaction commits and recheck the count
                db.session.execute(db.text("UPDATE schema_version SET note = note"))
            if db.session.scalar(db.select(db.func.count(Admin.id))) or 0:
                db.session.rollback()
                flash(_("The administrator was created by another process; please sign in"), "info")
                return redirect(url_for("admin.login"))
            admin = Admin(
                username=username,
                password=generate_password_hash(form.password.data),
                email=(form.email.data or "").strip().lower(),
            )
            db.session.add(admin)
            db.session.commit()
        except IntegrityError:
            # under concurrency another process may have created the account first; recheck and treat as install complete
            db.session.rollback()
            if db.session.scalar(db.select(db.func.count(Admin.id))):
                flash(_("The administrator was created by another process; please sign in"), "info")
                return redirect(url_for("admin.login"))
            raise
        finally:
            if lock_conn is not None:
                with contextlib.suppress(Exception):
                    lock_conn.execute(db.text("SELECT RELEASE_LOCK(:name)"), {"name": _SETUP_LOCK_NAME})
                lock_conn.close()
        login_user(admin, remember=False)
        session.permanent = True
        flash(_("Setup complete, welcome"), "success")
        return redirect(url_for("admin.panel"))
    return render_template("admin/setup.html", form=form)


def _reset_serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="password-reset")


def _make_reset_token(admin):
    """Issue a signed reset token containing uid and token_version."""
    return _reset_serializer().dumps({"uid": admin.id, "tv": admin.token_version})


@admin_bp.route("/forgot", methods=["GET", "POST"])
@rate_limit("forgot", limit=5, window_seconds=300, fail_closed=True)
def forgot():
    if current_user.is_authenticated:
        return redirect(url_for("admin.panel"))
    form = ForgotForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        email = (form.email.data or "").strip().lower()
        admin = db.session.scalar(db.select(Admin).filter_by(username=username))
        if admin and admin.email and admin.email == email:
            try:
                token = _make_reset_token(admin)
                reset_url = external_url_for("admin.reset", token=token)
                send_mail(
                    admin.email,
                    _("Reset Password"),
                    _("Click the link below to reset your password (valid for 30 minutes):\n\n%(url)s", url=reset_url),
                )
            except MailError as e:
                log.warning("failed to send password-reset email: %s", e)
        # return the same message whether or not the account was found, to prevent account enumeration
        flash(_("If the account exists and an email is bound, a recovery email has been sent"), "info")
        return redirect(url_for("admin.login"))
    return render_template("admin/forgot.html", form=form)


@admin_bp.route("/reset/<token>", methods=["GET", "POST"])
def reset(token):
    if current_user.is_authenticated:
        return redirect(url_for("admin.panel"))
    try:
        data = _reset_serializer().loads(token, max_age=current_app.config.get("RESET_TOKEN_MAX_AGE", 1800))
    except (SignatureExpired, BadSignature):
        flash(_("Reset link is invalid or expired"), "danger")
        return redirect(url_for("admin.forgot"))
    admin = db.session.get(Admin, data.get("uid"))
    tv = data.get("tv")
    if not admin or not isinstance(tv, int) or tv != admin.token_version:
        flash(_("Reset link is invalid or expired"), "danger")
        return redirect(url_for("admin.forgot"))
    form = ResetForm()
    if form.validate_on_submit():
        res = db.session.execute(
            update(Admin)
            .where(Admin.id == admin.id, Admin.token_version == tv)
            .values(
                password=generate_password_hash(form.new_pwd.data),
                token_version=Admin.token_version + 1,
            )
        )
        if res.rowcount != 1:
            db.session.rollback()
            flash(_("Reset link is invalid or expired"), "danger")
            return redirect(url_for("admin.forgot"))
        db.session.commit()
        flash(_("Password has been reset, please log in with the new password"), "success")
        return redirect(url_for("admin.login"))
    return render_template("admin/reset.html", form=form)


@admin_bp.route("/system_setting", methods=["GET", "POST"])
@admin_required
def system_setting():
    """System settings page: timezone, runtime parameters, SMTP mail, and the admin email."""
    setting = get_or_create_system_setting()
    form = SystemSettingForm(obj=setting)
    if request.method == "GET":
        form.admin_email.data = current_user.email
        form.mail_password.data = ""
        if setting.auto_schema_migrate is None:
            form.auto_schema_migrate.data = bool(current_app.config.get("AUTO_SCHEMA_MIGRATE", True))
        if setting.allow_schema_ahead is None:
            form.allow_schema_ahead.data = bool(current_app.config.get("ALLOW_SCHEMA_AHEAD", False))
        if setting.cookie_secure is None:
            form.cookie_secure.data = bool(current_app.config.get("SESSION_COOKIE_SECURE", False))
    if form.validate_on_submit():
        setting.timezone = form.timezone.data.strip()
        setting.follow_browser_tz = bool(form.follow_browser_tz.data)
        setting.page_size = form.page_size.data
        setting.log_level = form.log_level.data or ""
        setting.log_format = form.log_format.data or ""
        setting.slow_request_ms = form.slow_request_ms.data
        setting.slow_query_ms = form.slow_query_ms.data
        setting.static_max_age = form.static_max_age.data
        setting.session_lifetime = form.session_lifetime.data
        setting.reset_token_max_age = form.reset_token_max_age.data
        setting.auto_schema_migrate = bool(form.auto_schema_migrate.data)
        setting.allow_schema_ahead = bool(form.allow_schema_ahead.data)
        setting.cookie_secure = bool(form.cookie_secure.data)
        setting.mail_host = (form.mail_host.data or "").strip()
        setting.mail_port = form.mail_port.data or 587
        setting.mail_user = (form.mail_user.data or "").strip()
        if form.mail_password.data:
            setting.mail_password = encrypt_secret(form.mail_password.data.strip())
        setting.mail_from = (form.mail_from.data or "").strip().lower()
        setting.mail_use_ssl = bool(form.mail_use_ssl.data)
        setting.mail_use_tls = bool(form.mail_use_tls.data)
        current_user.email = (form.admin_email.data or "").strip().lower()
        db.session.commit()
        apply_runtime_settings(current_app)
        flash(_("System settings saved"), "success")
        return redirect(url_for("admin.system_setting"))
    if request.method == "POST":
        flash_form_errors(form)
    return render_template(
        "admin/system_setting.html",
        form=form,
        setting=setting,
        defaults=DEFAULT_RUNTIME_VALUES,
    )


@admin_bp.route("/system_setting/defaults", methods=["POST"])
@admin_required
def system_setting_defaults():
    """Write recommended defaults to the runtime parameters and apply them immediately."""
    setting = get_or_create_system_setting()
    for column, value in DEFAULT_RUNTIME_VALUES.items():
        setattr(setting, column, value)
    db.session.commit()
    apply_runtime_settings(current_app)
    flash(_("Default settings applied"), "success")
    return redirect(url_for("admin.system_setting"))


def _login_history_view():
    """Read recent login records and render the login-history page."""
    rows = (
        db.session.execute(
            db.select(LoginHistory).order_by(LoginHistory.create_time.desc(), LoginHistory.id.desc()).limit(50)
        )
        .scalars()
        .all()
    )
    records = [
        {
            "username": row.username,
            "ip": row.ip,
            "create_time": row.create_time,
            "success": bool(row.success),
        }
        for row in rows
    ]
    return render_template("admin/login_history.html", records=records)


@admin_bp.route("/login_history")
@admin_required
def login_history():
    """Login-history page."""
    return _login_history_view()


@admin_bp.route("/account", methods=["GET", "POST"])
@admin_required
def account():
    """Legacy-link compatibility: show the login history."""
    return _login_history_view()


@admin_bp.route("/mail_setting", methods=["GET", "POST"])
@admin_required
def mail_setting():
    """Legacy-link compatibility: redirect to the system settings page."""
    return redirect(url_for("admin.system_setting"))


@admin_bp.route("/mail_test", methods=["POST"])
@admin_required
def mail_test():
    """Send a test email to the current admin email."""
    to = (current_user.email or "").strip()
    if not to:
        flash(_("Set the admin mailbox in System Settings first"), "warning")
        return redirect(url_for("admin.system_setting"))
    try:
        send_mail(
            to,
            _("Mail Configuration Test"),
            _("This is a test email. If you received it, your SMTP configuration is correct."),
        )
        flash(_("Test email sent, please check your inbox (recipient: %(email)s)", email=to), "success")
    except MailError as e:
        log.warning("failed to send test email: %s", e)
        flash(_("Failed to send the test email; see the application log for details"), "danger")
    return redirect(url_for("admin.system_setting"))


def _backup_dir():
    path = os.path.join(project_root(), "backups")
    os.makedirs(path, exist_ok=True)
    return path


def _db_type():
    return (os.environ.get("BLOG_DB_TYPE") or "sqlite").strip().lower()


def _sqlite_db_path():
    """Absolute path of the current SQLite database file; returns None for non-file SQLite such as in-memory databases."""
    url = db.engine.url
    if url.get_backend_name() != "sqlite":
        return None
    database = url.database
    if not database or database == ":memory:":
        return None
    return os.path.abspath(database)


def _mysql_creds():
    return {
        "host": os.environ.get("BLOG_MYSQL_HOST") or "localhost",
        "user": os.environ.get("BLOG_MYSQL_USER") or "root",
        "pwd": os.environ.get("BLOG_MYSQL_PWD") or "",
        "db": os.environ.get("BLOG_MYSQL_DB") or "microblog",
    }


# TLS parameters vary by client; by default server-cert verification is required, and disabling is only allowed when an explicit local exception is configured
_TLS_VERIFY_CANDIDATES = (("--ssl-mode=VERIFY_IDENTITY",), ("--ssl-mode=VERIFY_CA",))
_TLS_DISABLE_CANDIDATES = (("--skip-ssl",), ("--ssl-mode=DISABLED",), ())


def _mysql_tls_args():
    """Build the mysql/mysqldump TLS parameters from config; do not auto-downgrade on certificate verification failure."""
    mode = os.environ.get("BLOG_MYSQL_TLS_MODE", "verify-identity").strip().lower()
    if mode in ("disabled", "none", "off"):
        if os.environ.get("BLOG_MYSQL_TLS_ALLOW_DISABLED", "").strip().lower() not in ("1", "true", "yes", "on"):
            raise RuntimeError(
                "Disabling MySQL TLS is forbidden; if you only use it on a trusted network, set BLOG_MYSQL_TLS_ALLOW_DISABLED=true"
            )
        return _TLS_DISABLE_CANDIDATES
    if mode in ("verify-identity", "verify-ca"):
        ordered = _TLS_VERIFY_CANDIDATES
        if mode == "verify-ca":
            ordered = tuple(reversed(ordered))
        ca = os.environ.get("BLOG_MYSQL_SSL_CA", "").strip()
        return tuple((*tls, "--ssl-ca", ca) if ca else tls for tls in ordered)
    if mode in ("preferred", "required"):
        return (("--ssl-mode=PREFERRED",), ("--ssl-mode=REQUIRED",), ())
    raise RuntimeError(f"Unsupported BLOG_MYSQL_TLS_MODE: {mode}")


# mysqldump compatibility parameter candidates, falling back to default behavior step by step:
#   --no-tablespaces: the business account lacks PROCESS privilege, so dump tablespace statements error out
#   --set-gtid-purged=OFF: GTID statements fail when the restore side lacks SUPER privilege
_MYSQLDUMP_EXTRA_CANDIDATES = (
    ("--no-tablespaces", "--set-gtid-purged=OFF"),
    ("--set-gtid-purged=OFF",),
    (),
)

# the parameter combination that last ran successfully, cached by client executable
_client_args_cache: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {}

# error signatures indicating the client does not recognize a parameter
_UNKNOWN_OPTION_MARKERS = ("unknown option", "unknown variable", "unrecognized option")


def _is_unknown_option_error(stderr):
    """Whether the client failed because it does not recognize the parameter (e.g. MySQL 8.4: unknown option '--skip-ssl')"""
    low = stderr.lower()
    return any(marker in low for marker in _UNKNOWN_OPTION_MARKERS)


def _arg_identity(arg):
    """Normalize a parameter name (strip leading dashes, strip =value, lowercase), used to match the reported parameter back to a candidate combination."""
    if "=" in arg:
        return arg.split("=", 1)[0].lstrip("-").lower()
    return arg.lstrip("-").lower()


def _unknown_option_name(stderr):
    """Extract the unrecognized parameter name from a client error; returns None if it cannot be parsed."""
    m = re.search(r"unknown (?:option|variable)\s+['\"]?(-?-?[A-Za-z0-9_=-]+)", stderr)
    if not m:
        return None
    arg = m.group(1)
    return arg.split("=", 1)[0].lstrip("-").lower() if "=" in arg else _arg_identity(arg)


def _run_db_client(build_cmd, binary, env, extra_candidates=((),), **kwargs):
    """Run a database client with TLS/extra-argument fallback; raise RuntimeError with stderr on failure."""
    if binary in _client_args_cache:
        combos = [_client_args_cache[binary]]
    else:
        combos = [(tls, extra) for tls in _mysql_tls_args() for extra in extra_candidates]
    i = 0
    while i < len(combos):
        tls_args, extra_args = combos[i]
        cmd = build_cmd(tls_args, extra_args)
        try:
            result = subprocess.run(cmd, capture_output=True, env=env, **kwargs)
        except FileNotFoundError:
            raise RuntimeError(
                f"{binary} client not found; please install the MySQL/MariaDB client first (it is built into the container image)"
            ) from None
        if result.returncode == 0:
            _client_args_cache[binary] = (tls_args, extra_args)
            return result
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        if _is_unknown_option_error(stderr):
            bad = _unknown_option_name(stderr)
            j = i + 1
            if bad:
                # parameters shaped like --ssl-mode=X: skip only when the value is the same, other values may still be tried
                bad_args = {_arg_identity(a): a for a in (*combos[i][0], *combos[i][1])}
                skip_arg = bad_args.get(bad)
                while j < len(combos) and skip_arg in (*combos[j][0], *combos[j][1]):
                    j += 1
            log.warning(
                "%s client does not support %s, trying the next candidate parameter", binary, bad or "this parameter"
            )
            i = j
            continue
        raise RuntimeError(stderr or f"{binary} exited with code {result.returncode}")
    raise RuntimeError(f"No usable parameter combination found for {binary}; please check the client version")


def _safe_backup_name(name):
    """Allow only plain filenames matching backup_* / mysql_backup_* / sqlite_backup_*, to prevent path traversal."""
    if not name or name != os.path.basename(name) or name.startswith("."):
        return False
    return name.startswith(("backup_", "mysql_backup_", "sqlite_backup_")) and name.endswith((".zip", ".db", ".sql"))


def _resolved_backup_path(name):
    """Resolve a backup filename to an absolute path inside the backups directory; returns None for invalid names."""
    if not _safe_backup_name(name):
        return None
    return safe_join(_backup_dir(), name)


def _list_backups(backup_dir):
    files = []
    for name in os.listdir(backup_dir):
        if not _safe_backup_name(name):
            continue
        p = os.path.join(backup_dir, name)
        if os.path.isfile(p):
            st = os.stat(p)
            files.append(
                {
                    "name": name,
                    "size": st.st_size,
                    "mtime_str": from_epoch(st.st_mtime),
                }
            )
    files.sort(key=lambda x: x["name"], reverse=True)
    return files


def _mysqldump_cmd(creds, tls_args, extra_args=()):
    """Build the mysqldump command with safe defaults and candidate compatibility arguments."""
    return [
        "mysqldump",
        "--single-transaction",
        "--skip-add-locks",
        "--default-character-set=utf8mb4",
        *tls_args,
        *extra_args,
        "-h",
        creds["host"],
        "-u",
        creds["user"],
        creds["db"],
    ]


def _mysql_restore_cmd(creds, tls_args, extra_args=()):
    """Assemble the mysql restore command line (dump content fed from stdin); tls_args semantics are the same as _mysqldump_cmd."""
    return [
        "mysql",
        "--default-character-set=utf8mb4",
        "--connect-timeout=10",
        *tls_args,
        "-h",
        creds["host"],
        "-u",
        creds["user"],
        creds["db"],
    ]


def _strip_lock_statements(data: bytes) -> bytes:
    """Filter LOCK/UNLOCK TABLES lines from a dump to avoid being blocked by metadata locks during restore."""
    return b"\n".join(
        line for line in data.split(b"\n") if not line.lstrip().startswith((b"LOCK TABLES", b"UNLOCK TABLES"))
    )


def _rollback_mysql_restore(snapshot_name: str) -> bool:
    """After a failed restore, re-import once from the pre-restore snapshot; returns whether the rollback succeeded."""
    try:
        data, kind = _backup_payload(os.path.join(_backup_dir(), snapshot_name))
        if kind != "sql":
            log.error("restore rollback snapshot type anomaly: %s", kind)
            return False
        c = _mysql_creds()
        env = os.environ.copy()
        env["MYSQL_PWD"] = c["pwd"]
        db.session.remove()
        db.engine.dispose()
        _run_db_client(partial(_mysql_restore_cmd, c), "mysql", env, input=_strip_lock_statements(data), timeout=120)
        db.engine.dispose()
        with db.engine.connect() as conn:
            return bool(conn.execute(db.text("SELECT COUNT(*) FROM admin")).scalar())
    except Exception as e:
        log.error("restore rollback failed: %s", e, exc_info=True)
        return False


def _flash_restore_failure():
    """Produce a restore-failure hint based on the database type and rollback result."""
    if current_app.config.get("RESTORE_ISOLATED"):
        flash(
            _(
                "Restore failed and rollback did not complete. The site is now in restore isolation mode; resolve the issue and run the restore again"
            ),
            "danger",
        )
    elif _db_type() == "mysql":
        flash(
            _(
                "Restore failed; the database has been rolled back to its pre-restore state. See the application log for details"
            ),
            "danger",
        )
    else:
        flash(_("Restore failed; see the application log for details"), "danger")


def mark_restore_isolated():
    """Enter restore isolation: set the config flag and persist the marker file so it survives cross-process restarts."""
    current_app.config["RESTORE_ISOLATED"] = True
    log.error("restore failed and rollback is incomplete, site entering restore-isolation state")
    marker = restore_isolated_marker_path()
    try:
        os.makedirs(os.path.dirname(marker), exist_ok=True)
        with open(marker, "w", encoding="utf-8") as f:
            f.write(backup_stamp())
    except OSError:
        log.error(
            "failed to write the restore-isolation marker file; isolation state will be lost on process restart",
            exc_info=True,
        )


def clear_restore_isolated():
    """Leave restore isolation: clear the config flag and the marker file."""
    current_app.config["RESTORE_ISOLATED"] = False
    try:
        os.remove(restore_isolated_marker_path())
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("failed to delete the restore-isolation marker file", exc_info=True)


def _create_backup(backup_dir, tag=""):
    """Create a zip backup containing one database dump file and return its path."""
    timestamp = backup_stamp()
    db_prefix = "mysql" if _db_type() == "mysql" else "sqlite"
    zip_name = f"{db_prefix}_backup_{timestamp}{tag}.zip"
    zip_path = os.path.join(backup_dir, zip_name)
    if _db_type() == "mysql":
        c = _mysql_creds()
        env = os.environ.copy()
        env["MYSQL_PWD"] = c["pwd"]
        inner_name = f"{db_prefix}_backup_{timestamp}.sql"
        result = _run_db_client(
            partial(_mysqldump_cmd, c),
            "mysqldump",
            env,
            extra_candidates=_MYSQLDUMP_EXTRA_CANDIDATES,
            timeout=120,
        )
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(inner_name, result.stdout)
        return zip_name
    # SQLite: use VACUUM INTO to produce a consistent snapshot, avoiding hot-copy corruption
    inner_name = f"{db_prefix}_backup_{timestamp}.db"
    snapshot_path = os.path.join(backup_dir, f".snapshot_{timestamp}.db")
    try:
        with db.engine.begin() as conn:
            conn.execute(db.text("VACUUM INTO :path"), {"path": snapshot_path})
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(snapshot_path, arcname=inner_name)
    finally:
        try:
            if os.path.exists(snapshot_path):
                os.remove(snapshot_path)
        except OSError:
            pass
    return zip_name


def _backup_payload(path):
    """Read backup content as (bytes, kind), where kind is in {"db", "sql"}. Compatible with .zip and legacy .db/.sql."""
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            for n in zf.namelist():
                if n.endswith(".db"):
                    return zf.read(n), "db"
                if n.endswith(".sql"):
                    return zf.read(n), "sql"
        raise ValueError("no database file found inside the zip")
    if path.endswith(".db"):
        with open(path, "rb") as f:
            return f.read(), "db"
    with open(path, "rb") as f:
        return f.read(), "sql"


@admin_bp.route("/backup", methods=["GET", "POST"])
@admin_required
def backup():
    backup_dir = _backup_dir()
    if request.method == "POST":
        try:
            filename = _create_backup(backup_dir)
            flash(_("Backup succeeded: %(name)s", name=filename), "success")
        except Exception as e:
            # the raw error contains mysqldump stderr (DB host / database name / account), do not show it on the page
            log.error("backup failed: %s", e, exc_info=True)
            flash(_("Backup failed; see the application log for details"), "danger")
        return redirect(url_for("admin.backup"))
    return render_template("admin/backup.html", backups=_list_backups(backup_dir), db_type=_db_type())


@admin_bp.route("/backup/download/<name>")
@admin_required
def backup_download(name):
    if not _safe_backup_name(name):
        abort(404)
    return send_from_directory(_backup_dir(), name, as_attachment=True)


@admin_bp.route("/backup/delete/<name>", methods=["POST"])
@admin_required
def backup_delete(name):
    path = _resolved_backup_path(name)
    if not path:
        abort(404)
    try:
        os.remove(path)
        flash(_("Backup deleted"), "success")
    except OSError:
        flash(_("Deletion failed"), "danger")
    return redirect(url_for("admin.backup"))


@admin_bp.route("/migrate", methods=["GET", "POST"])
@admin_required
def migrate_db():
    """Database schema migration page: show current / target version and pending migrations, supports manual triggering."""
    if request.method == "POST":
        try:
            light_failures = init_db()
            applied = run_schema_migrations()
        except Exception as e:
            log.error("database migration failed: %s", e, exc_info=True)
            flash(_("Database migration failed; see the application log for details"), "danger")
            return redirect(url_for("admin.migrate_db"))
        if light_failures:
            current_app.config["LIGHT_MIGRATE_FAILED"] = True
            current_app.config["SCHEMA_UPGRADE_PENDING"] = True
            flash(
                _(
                    "Not all migrations succeeded (%(steps)s); see the application log for details",
                    steps="、".join(light_failures),
                ),
                "danger",
            )
            return redirect(url_for("admin.migrate_db"))
        current_app.config["LIGHT_MIGRATE_FAILED"] = False
        if applied:
            names = "、".join(f"v{v}（{desc}）" for v, desc in applied)
            flash(_("Migration complete: %(names)s", names=names), "success")
        else:
            flash(_("The database is already at the latest schema version; no migration is needed"), "info")
        current_app.config["SCHEMA_UPGRADE_PENDING"] = False
        return redirect(url_for("admin.migrate_db"))

    current = sync_schema_version()
    pending = pending_schema_migrations(current)
    if current_app.config.get("LIGHT_MIGRATE_FAILED"):
        flash(
            _(
                "Not all database schema checks completed; the site is in maintenance mode. Click the button below to retry migration"
            ),
            "danger",
        )
    ahead = current is not None and schema_version_cmp(current, SCHEMA_VERSION) > 0
    ver_cmp = 1 if current is None else schema_version_cmp(current, SCHEMA_VERSION)
    up_to_date = not pending and not ahead and ver_cmp == 0
    migration_missing = not pending and not ahead and ver_cmp < 0
    history = (
        db.session.execute(
            db.select(SchemaVersion).order_by(SchemaVersion.applied_time.desc(), SchemaVersion.version.desc())
        )
        .scalars()
        .all()
    )
    return render_template(
        "admin/migrate_db.html",
        current_version=current,
        target_version=SCHEMA_VERSION,
        pending=pending,
        up_to_date=up_to_date,
        migration_missing=migration_missing,
        ahead=ahead,
        history=history[:20],
        auto_migrate=current_app.config.get("AUTO_SCHEMA_MIGRATE", True),
    )


# restore mutual exclusion: the in-process lock covers a single worker, the cross-process lock covers multi-worker concurrent restores
_restore_lock = threading.Lock()
# a lock file older than this many seconds is considered stale
_RESTORE_LOCK_STALE_SECONDS = 3600
# the lock-file handle held by this process: (fd, path); None when not held
_restore_lock_file = None


def _acquire_restore_file_lock() -> bool:
    """Acquire the cross-process restore lock; return False when held and degrade on filesystem errors."""
    global _restore_lock_file
    path = os.path.join(_backup_dir(), ".restore.lock")
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            stale = time.time() - os.path.getmtime(path) > _RESTORE_LOCK_STALE_SECONDS
            if not stale:
                return False
            log.warning("found stale restore lock (older than %ss), taking over: %s", _RESTORE_LOCK_STALE_SECONDS, path)
            os.remove(path)
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return False
    except OSError as e:
        log.warning("failed to create the restore lock file, degrading to an in-process lock: %s", e)
        _restore_lock_file = None
        return True
    with contextlib.suppress(OSError):
        os.write(fd, str(os.getpid()).encode("ascii"))
    _restore_lock_file = (fd, path)
    return True


def _release_restore_file_lock():
    """Release the cross-process restore lock (close the handle and delete the lock file)"""
    global _restore_lock_file
    if not _restore_lock_file:
        return
    fd, path = _restore_lock_file
    _restore_lock_file = None
    with contextlib.suppress(OSError):
        os.close(fd)
    with contextlib.suppress(OSError):
        os.remove(path)


def _request_worker_recycle() -> bool:
    """Ask the gunicorn master to gracefully restart workers after a database restore.

    Other workers' pooled connections may still serve the pre-restore database; a graceful
    SIGHUP makes them reopen connections. Return False for non-gunicorn servers.
    """
    if os.name != "posix":
        return False
    try:
        with open(f"/proc/{os.getppid()}/cmdline", "rb") as f:
            cmdline = f.read().decode("utf-8", "replace")
    except OSError:
        return False
    if "gunicorn" not in cmdline:
        return False
    sighup = getattr(
        signal, "SIGHUP", None
    )  # Windows has no SIGHUP; the posix guard already intercepted, this is for type checking and double safety
    if sighup is None:
        return False
    try:
        os.kill(os.getppid(), sighup)
    except OSError as e:
        log.warning("failed to send SIGHUP to gunicorn, please restart the service manually: %s", e)
        return False
    log.info("requested a graceful gunicorn restart to ensure all workers reopen the restored database")
    return True


_REQUIRED_BACKUP_TABLES = frozenset(
    {
        "admin",
        "article",
        "banner",
        "category",
        "comment",
        "login_attempt",
        "login_history",
        "rate_limit",
        "rate_limit_counter",
        "reply",
        "schema_version",
        "site_setting",
        "system_settings",
        "vote_log",
    }
)


def _missing_backup_tables(tables) -> list[str]:
    """Return the names of core tables missing from the backup."""
    return sorted(_REQUIRED_BACKUP_TABLES - set(tables))


def _verify_sqlite_backup_file(path: str):
    """Validate backup integrity, core tables and admin data before restoring SQLite.

    Uses an independent engine on the temporary backup file and never touches the live DB.
    """
    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{Path(path).as_posix()}")
    try:
        try:
            with engine.connect() as conn:
                status = conn.execute(db.text("PRAGMA integrity_check")).scalar()
                if str(status).strip().lower() != "ok":
                    raise RuntimeError(
                        _("Restore failed: the backup is corrupted (SQLite integrity_check: %(status)s)", status=status)
                    )
                tables = {row[0] for row in conn.execute(db.text("SELECT name FROM sqlite_master WHERE type='table'"))}
                missing = _missing_backup_tables(tables)
                if missing:
                    raise RuntimeError(
                        _(
                            "Incomplete restore: the backup is missing core tables (%(tables)s); make sure this is a complete database backup of the blog"
                        )
                        % {"tables": ", ".join(missing)},
                    )
                admin_count = conn.execute(db.text("SELECT COUNT(*) FROM admin")).scalar()
            if not admin_count:
                raise RuntimeError(
                    _(
                        "Incomplete restore: the admin table is empty, so you cannot sign in to the admin panel after restoration; run the restore again"
                    )
                )
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(_("Restore failed: the backup is not a valid SQLite database (%(err)s)", err=e)) from e
    finally:
        engine.dispose()


def _restore_sqlite_database(data: bytes) -> bool:
    """Validate and atomically replace the SQLite database; return whether a manual restart is needed.

    Validation happens before replacement. Atomic replacement lets other workers keep the
    complete old inode rather than reading a partially written file. On Windows, an exclusive
    lock may force an in-place overwrite; if worker recycling also fails, the return value
    asks the caller to tell the operator to restart manually.
    """
    path = _sqlite_db_path()
    if not path:
        raise RuntimeError(
            _(
                "The current database is not file-backed SQLite (for example, an in-memory database), so it cannot be restored from this backup. Use MySQL instead, or set BLOG_SQLITE_PATH to the database file and try again"
            )
        )
    # return the connection and clear the connection pool, otherwise the file is occupied on Windows and cannot be swapped
    db.session.remove()
    db.engine.dispose()
    tmp_path = f"{path}.restore-{os.getpid()}.tmp"
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        _verify_sqlite_backup_file(tmp_path)
        atomic = True
        try:
            os.replace(tmp_path, path)
        except OSError as e:
            atomic = False
            log.warning("atomic SQLite database swap failed (%s), falling back to in-place overwrite: %s", e, path)
            with open(path, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
    # discard the pre-restore connection cache so subsequent requests read the new file
    db.engine.dispose()
    recycled = _request_worker_recycle()
    if not atomic:
        log.warning(
            "SQLite restore used a non-atomic overwrite; if the site behaves abnormally please restart the service"
        )
    return (not atomic) and not recycled


@admin_bp.route("/backup/restore/<name>", methods=["POST"])
@admin_required
def backup_restore(name):
    path = _resolved_backup_path(name)
    if not path:
        abort(404)
    if not os.path.isfile(path):
        flash(_("Backup file does not exist"), "danger")
        return redirect(url_for("admin.backup"))
    if not _restore_lock.acquire(blocking=False):
        flash(_("A restore task is already running; do not submit it again"), "warning")
        return redirect(url_for("admin.backup"))
    try:
        if not _acquire_restore_file_lock():
            flash(
                _("A restore task is already running (possibly in another process or tab); please try again later"),
                "warning",
            )
            return redirect(url_for("admin.backup"))
        data, _kind = _backup_payload(path)
        # validate the backup type by the actual content inside the zip, to prevent restoring across database types by mistake
        if _db_type() == "mysql" and _kind != "sql":
            flash(
                _(
                    "Restore failed: this backup is SQLite (.db) format and cannot be restored into a MySQL database; migrate data manually if needed"
                ),
                "danger",
            )
            return redirect(url_for("admin.backup"))
        if _db_type() == "sqlite" and _kind != "db":
            flash(
                _(
                    "Restore failed: this backup is MySQL (.sql) format and cannot be restored into a SQLite database; migrate data manually if needed"
                ),
                "danger",
            )
            return redirect(url_for("admin.backup"))
        if _db_type() == "mysql":
            data = _strip_lock_statements(data)
        # auto-backup once before restoring (filename carries the _snapshot marker) to enable rollback
        try:
            snapshot_name = _create_backup(_backup_dir(), tag="_snapshot")
        except Exception as e:
            log.error("failed to create the pre-restore snapshot, restore aborted: %s", e, exc_info=True)
            flash(
                _(
                    "Failed to create the pre-restore snapshot; restore aborted and the database was not changed. See the application log for details"
                ),
                "danger",
            )
            return redirect(url_for("admin.backup"))
        restart_needed = False
        if _db_type() == "mysql":
            c = _mysql_creds()
            env = os.environ.copy()
            env["MYSQL_PWD"] = c["pwd"]
            try:
                # return the current request's connection and clear the pool to avoid metadata locks blocking the restore side's DROP TABLE
                db.session.remove()
                db.engine.dispose()
                _run_db_client(partial(_mysql_restore_cmd, c), "mysql", env, input=data, timeout=120)
                db.engine.dispose()
                with db.engine.connect() as conn:
                    tables = {
                        row[0]
                        for row in conn.execute(
                            db.text(
                                "SELECT table_name FROM information_schema.tables "
                                "WHERE table_schema = :db AND table_type = 'BASE TABLE'"
                            ),
                            {"db": c["db"]},
                        )
                    }
                    missing = _missing_backup_tables(tables)
                    admin_count = 0
                    if not missing:
                        admin_count = conn.execute(db.text("SELECT COUNT(*) FROM admin")).scalar()
                if missing:
                    raise RuntimeError(
                        _(
                            "Incomplete restore: the backup is missing core tables (%(tables)s); run the restore again or use a complete backup"
                        )
                        % {"tables": ", ".join(missing)},
                    )
                if not admin_count:
                    raise RuntimeError(
                        _("Incomplete restore: the admin table is missing or empty; run the restore again")
                    )
                # request a graceful gunicorn restart so other workers rebuild their connections
                _request_worker_recycle()
            except Exception:
                if _rollback_mysql_restore(snapshot_name):
                    log.info("restore failed, rolled back from the pre-restore snapshot")
                    raise
                mark_restore_isolated()
                raise
        else:
            restart_needed = _restore_sqlite_database(data)
        clear_restore_isolated()
        flash(_("Restore succeeded"), "success")
        if restart_needed:
            flash(
                _(
                    "Note: this restore could not be reloaded automatically (atomic replacement was not used and a graceful service reload could not be triggered). Restart the service once (gunicorn/container) before continuing; otherwise other processes may still read the old data"
                ),
                "warning",
            )
    except subprocess.TimeoutExpired:
        log.error("MySQL restore timed out", exc_info=True)
        _flash_restore_failure()
    except Exception as e:
        # after an exception the Session is in a pending-rollback state; rollback first before degrading
        db.session.rollback()
        log.error("restore failed: %s", e, exc_info=True)
        _flash_restore_failure()
    finally:
        _release_restore_file_lock()
        _restore_lock.release()
    return redirect(url_for("admin.backup"))
