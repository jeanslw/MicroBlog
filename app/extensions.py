"""Central place for Flask extension instances: created here and initialized by create_app() via init_app."""

import logging
import time
from datetime import timedelta
from functools import wraps
from urllib.parse import urlparse, urlsplit

from flask import current_app, flash, redirect, request, url_for
from flask_babel import _
from flask_babel import lazy_gettext as _l
from flask_login import LoginManager, current_user
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import CSRFProtect
from sqlalchemy import and_, case, or_, update
from sqlalchemy.exc import IntegrityError

from app.timeutil import BROWSER_TZ_COOKIE, DEFAULT_TIMEZONE, TIMEZONE_CHOICES, UTC_FORMAT, utc_now, utc_now_str
from app.utils import asset_url_exists

# extension instances (not bound to an app)
db = SQLAlchemy()
login_manager = LoginManager()
csrf = CSRFProtect()

login_manager.login_view = "admin.login"
login_manager.login_message_category = "warning"


log = logging.getLogger("blog")


@login_manager.user_loader
def load_user(user_id: str):
    from app.models import Admin

    try:
        # the session identifier is "id:token_version" (see Admin.get_id);
        # legacy format (plain ID) and version mismatch are treated as invalid, forcing re-login
        uid, sep, tv = user_id.partition(":")
        admin = db.session.get(Admin, int(uid))
        if not sep or admin is None or str(admin.token_version) != tv:
            return None
        return admin
    except (TypeError, ValueError):
        return None
    except Exception as e:
        # must rollback: after a query failure the Session is in a pending-rollback state,
        # otherwise any subsequent query in the same request raises PendingRollbackError
        db.session.rollback()
        log.warning("load_user query failed, degrading to anonymous: %s", e)
        return None


def get_client_ip() -> str:
    """Get the real client IP; ProxyFix must first be configured with the trusted proxy hop count."""
    return request.remote_addr or "unknown"


def external_url_for(endpoint: str, **values) -> str:
    """Generate an absolute URL, preferring CANONICAL_URL; fall back to request.host_url when unset."""
    from flask import current_app

    canonical = (current_app.config.get("CANONICAL_URL") or "").rstrip("/")
    if canonical:
        # join relative paths against CANONICAL_URL, guaranteeing a trusted scheme and host
        from urllib.parse import urljoin

        return urljoin(canonical + "/", url_for(endpoint, **values).lstrip("/"))
    return url_for(endpoint, _external=True, **values)


# login-failure lock threshold; lock_seconds is passed by the caller
LOGIN_FAIL_LOCK_THRESHOLD = 5


def check_login_lock(ip: str, username: str):
    """Check whether login is locked, returning (locked, remain_seconds)"""
    from app.models import LoginAttempt

    try:
        rec = db.session.execute(db.select(LoginAttempt).filter_by(ip=ip, username=username)).scalar_one_or_none()
    except Exception:
        # allow on DB exception
        log.warning("login_lock query failed, allowing", exc_info=True)
        return False, 0

    if not rec:
        return False, 0
    if rec.fail_count >= LOGIN_FAIL_LOCK_THRESHOLD and rec.lock_until and time.time() < rec.lock_until:
        return True, int(rec.lock_until - time.time())
    if rec.fail_count >= LOGIN_FAIL_LOCK_THRESHOLD and rec.lock_until and time.time() >= rec.lock_until:
        db.session.delete(rec)
        db.session.commit()
    return False, 0


def record_login_fail(ip: str, username: str, lock_seconds: int = 300) -> int:
    """Increment failures atomically, lock at the threshold, and return the current count."""
    from app.models import LoginAttempt

    try:
        now_epoch = int(time.time())
        now = utc_now_str()
        try:
            db.session.execute(
                db.insert(LoginAttempt).values(ip=ip, username=username, fail_count=1, lock_until=0, update_time=now)
            )
            db.session.commit()
            return 1
        except IntegrityError:
            db.session.rollback()
        db.session.execute(
            update(LoginAttempt)
            .where(LoginAttempt.ip == ip, LoginAttempt.username == username)
            .values(
                fail_count=LoginAttempt.fail_count + 1,
                update_time=now,
                lock_until=case(
                    (
                        and_(
                            LoginAttempt.fail_count + 1 >= LOGIN_FAIL_LOCK_THRESHOLD,
                            or_(LoginAttempt.lock_until.is_(None), LoginAttempt.lock_until <= now_epoch),
                        ),
                        now_epoch + lock_seconds,
                    ),
                    else_=LoginAttempt.lock_until,
                ),
            )
        )
        db.session.commit()
        count = db.session.scalar(
            db.select(LoginAttempt.fail_count).where(LoginAttempt.ip == ip, LoginAttempt.username == username)
        )
        return int(count or 0)
    except Exception:
        db.session.rollback()
        log.warning("record_login_fail failed, skipping recording", exc_info=True)
        return 0


def clear_login_fail(ip: str, username: str):
    """Clear the failure record after a successful login"""
    from app.models import LoginAttempt

    try:
        rec = db.session.execute(db.select(LoginAttempt).filter_by(ip=ip, username=username)).scalar_one_or_none()
        if rec:
            db.session.delete(rec)
            db.session.commit()
    except Exception:
        db.session.rollback()
        log.warning("clear_login_fail failed, skipping cleanup", exc_info=True)


# login-record retention period and cleanup throttling
LOGIN_HISTORY_RETENTION_DAYS = 90
LOGIN_ATTEMPT_RETENTION_DAYS = 30
_LOGIN_RECORD_CLEANUP_INTERVAL = 3600
_login_records_last_cleanup = 0.0


def _maybe_cleanup_login_records():
    """Clean up login history and expired failure counts according to the retention period; runs at most once per hour."""
    global _login_records_last_cleanup
    if time.time() - _login_records_last_cleanup < _LOGIN_RECORD_CLEANUP_INTERVAL:
        return
    _login_records_last_cleanup = time.time()
    from app.models import LoginAttempt, LoginHistory

    history_cutoff = (utc_now() - timedelta(days=LOGIN_HISTORY_RETENTION_DAYS)).strftime(UTC_FORMAT)
    attempt_cutoff = (utc_now() - timedelta(days=LOGIN_ATTEMPT_RETENTION_DAYS)).strftime(UTC_FORMAT)
    db.session.execute(db.delete(LoginHistory).where(LoginHistory.create_time < history_cutoff))
    db.session.execute(db.delete(LoginAttempt).where(LoginAttempt.update_time < attempt_cutoff))
    db.session.commit()


def record_login_history(username: str, ip: str, success: bool):
    """Write a login-history record; a write failure does not affect the login flow."""
    from app.models import LoginHistory

    try:
        try:
            _maybe_cleanup_login_records()
        except Exception:
            db.session.rollback()
            log.warning("expired login-record cleanup failed", exc_info=True)
        db.session.add(LoginHistory(username=username, ip=ip, success=bool(success), create_time=utc_now_str()))
        db.session.commit()
    except Exception:
        db.session.rollback()
        log.warning("failed to write login history", exc_info=True)


def admin_required(f):
    """Decorator: require an admin login (based on Flask-Login current_user)"""
    from flask_login import login_required

    @wraps(f)
    @login_required
    def decorated(*args, **kwargs):
        from app.models import Admin

        if not isinstance(current_user, Admin):
            flash(_("Please log in as an administrator first"), "warning")
            return redirect(url_for("admin.login"))
        return f(*args, **kwargs)

    return decorated


def _default_global_context():
    """Default values for global template context (used when the DB is unavailable / maintenance mode awaits migration)."""
    return {
        "categories": [],
        "all_article_count": 0,
        "site_name": "Blog",
        "site_logo": "",
        "site_favicon": "",
        "about_nickname": "",
        "banner_list": [],
        "site_bg_style": "bg1",
        "site_bg_custom": "",
        "comments_enabled": True,
        "rss_enabled": True,
        "atom_enabled": True,
        "site_sidebar_style": "book",
        "site_timezone": DEFAULT_TIMEZONE,
        "display_timezone": DEFAULT_TIMEZONE,
        "follow_browser_tz": True,
        "timezone_choices": TIMEZONE_CHOICES,
        "browser_tz_cookie": BROWSER_TZ_COOKIE,
    }


def fetch_global_context():
    """Fetch global template data: categories + total + banners + site name; return defaults on DB exception."""
    try:
        if current_app.config.get("SCHEMA_UPGRADE_PENDING"):
            return _default_global_context()
    except RuntimeError:
        pass  # no application context (CLI scenario), use the normal query path

    from app.database import get_about_profile, get_site_setting
    from app.models import Article, Banner, Category

    try:
        cats = db.session.execute(
            db.select(
                Category.id,
                Category.cat_name,
                Category.tag_text,
                Category.create_time,
                db.func.count(Article.id).label("art_count"),
            )
            .outerjoin(Article, db.and_(Category.id == Article.category_id, Article.status == "publish"))
            .group_by(Category.id)
            .order_by(Category.id.desc())
        ).all()
        total_art = db.session.scalar(db.select(db.func.count(Article.id)).filter(Article.status == "publish")) or 0
        banner_list = (
            db.session.execute(db.select(Banner).filter(Banner.is_active.is_(True)).order_by(Banner.sort.desc()))
            .scalars()
            .all()
        )
        site = get_site_setting()
        site_name = (site.site_name or "Blog") if site else "Blog"
        site_logo = (site.logo_path or "") if site else ""
        if not asset_url_exists(site_logo):
            site_logo = ""
        site_favicon = (site.favicon_path or "") if site else ""
        if site_favicon and not site_favicon.startswith(("http://", "https://")):
            site_favicon = "/" + site_favicon.lstrip("/")
        about_nickname = ""
        about = get_about_profile()
        if about is not None:
            about_nickname = about.about_nickname or ""
        site_bg_style = (site.bg_style or "bg1") if site else "bg1"
        site_bg_custom = (site.bg_custom or "") if site else ""
        raw_comments_enabled = site.comments_enabled if site else None
        comments_enabled = True if raw_comments_enabled is None else bool(raw_comments_enabled)
        rss_enabled = True if site is None else bool(getattr(site, "rss_enabled", True))
        atom_enabled = True if site is None else bool(getattr(site, "atom_enabled", True))
        site_sidebar_style = (site.sidebar_style or "book") if site else "book"
    except Exception:
        # same as load_user: rollback first then degrade, otherwise all subsequent rendering queries fail
        db.session.rollback()
        log.error("global template context database error", exc_info=True)
        return _default_global_context()
    from app.settings import timezone_context

    context = {
        "categories": cats,
        "all_article_count": total_art,
        "site_name": site_name,
        "site_logo": site_logo,
        "site_favicon": site_favicon,
        "about_nickname": about_nickname,
        "banner_list": banner_list,
        "site_bg_style": site_bg_style,
        "site_bg_custom": site_bg_custom,
        "comments_enabled": comments_enabled,
        "rss_enabled": rss_enabled,
        "atom_enabled": atom_enabled,
        "site_sidebar_style": site_sidebar_style,
    }
    context.update(timezone_context())
    return context


def safe_url(url: str) -> str:
    """Protocol whitelist for external links: only http(s) passes through; add https:// when no protocol; return empty string otherwise."""
    if not url:
        return ""
    candidate = url.strip()
    if not candidate:
        return ""
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return ""
    if parsed.scheme:
        return candidate if parsed.scheme in ("http", "https") else ""
    try:
        host = urlsplit("//" + candidate).hostname or ""
    except ValueError:
        return ""
    if not host:
        return ""
    return "https://" + candidate


def safe_redirect_path(target: str | None) -> str | None:
    """Return a safe site-relative redirect path, or None for external/invalid targets."""
    if not target or not target.strip():
        return None
    try:
        parts = urlsplit(target.strip())
    except ValueError:
        return None
    # reject non-http(s) pseudo-protocols (e.g. javascript:, data:)
    if parts.scheme and parts.scheme not in ("http", "https"):
        return None
    # full URLs with a hostname are allowed only for same-origin
    if parts.netloc and parts.netloc != request.host:
        return None
    # strip leading slashes and backslashes, then always prepend the constant "/", preventing //evil.com and /\evil.com
    safe = "/" + parts.path.lstrip("/\\").replace("\\", "/")
    if parts.query:
        safe += "?" + parts.query
    return safe


# field name -> localized label
_FIELD_LABEL_KEYS = {
    "username": _l("Username"),
    "content": _l("Content"),
    "cat_name": _l("Category Name"),
    "tag_text": _l("Tag"),
    "banner_img": _l("Banner Image"),
    "link_url": _l("Link URL"),
    "title": _l("Title"),
    "desc_text": _l("Description"),
    "sort_num": _l("Sort Order"),
    "mail_host": _l("SMTP Server"),
    "mail_port": _l("Port"),
    "mail_user": _l("Username"),
    "mail_password": _l("Password"),
    "mail_from": _l("Sender Email"),
    "site_name": _l("Site Name"),
    "timezone": _l("Default Time Zone"),
    "rss_enabled": _l("Enable RSS"),
    "atom_enabled": _l("Enable Atom"),
    "admin_email": _l("Admin Mailbox"),
    "page_size": _l("Items per Page"),
    "log_level": _l("Log Level"),
    "log_format": _l("Log Format"),
    "about_nickname": _l("Nickname"),
    "about_email": _l("Email"),
    "about_github": _l("GitHub Link"),
    "about_homepage": _l("Homepage"),
    "about_bio": _l("Bio"),
}


def flash_form_errors(form) -> None:
    """Flash WTForms validation errors as 'field label: error'; field names are already localized."""
    for field, errs in form.errors.items():
        label = _FIELD_LABEL_KEYS.get(field, field)
        for err in errs:
            flash(f"{_(label)}: {err}", "danger")


def _rate_limit_window_str(window_seconds: int) -> str:
    """Return the UTC start of the fixed rate-limit bucket containing now."""
    epoch = int(time.time()) // window_seconds * window_seconds
    return time.strftime(UTC_FORMAT, time.gmtime(epoch))


def check_and_record_rate_limit(
    action: str, ip: str, limit: int, window_seconds: int = 300, *, fail_closed: bool = False
) -> bool:
    """Record one hit and return whether allowed; database errors reject only when fail_closed=True."""
    from app.models import RateLimitCounter

    try:
        floor = _rate_limit_window_str(window_seconds)

        def _conditional_increment():
            return db.session.execute(
                update(RateLimitCounter)
                .where(
                    RateLimitCounter.action == action,
                    RateLimitCounter.ip == ip,
                    or_(RateLimitCounter.window_start < floor, RateLimitCounter.count < limit),
                )
                .values(
                    count=case((RateLimitCounter.window_start < floor, 1), else_=RateLimitCounter.count + 1),
                    window_start=case(
                        (RateLimitCounter.window_start < floor, floor), else_=RateLimitCounter.window_start
                    ),
                )
            )

        db.session.execute(
            db.delete(RateLimitCounter).where(RateLimitCounter.action == action, RateLimitCounter.window_start < floor)
        )
        res = _conditional_increment()
        db.session.commit()
        if res.rowcount == 1:
            return True
        exists = db.session.scalar(
            db.select(RateLimitCounter.id).where(RateLimitCounter.action == action, RateLimitCounter.ip == ip)
        )
        if exists is not None:
            return False
        try:
            db.session.execute(db.insert(RateLimitCounter).values(action=action, ip=ip, window_start=floor, count=1))
            db.session.commit()
            return True
        except IntegrityError:
            db.session.rollback()
            res = _conditional_increment()
            db.session.commit()
            return res.rowcount == 1
    except Exception:
        db.session.rollback()
        if fail_closed:
            log.warning("rate_limit database error, rejecting action=%s ip=%s", action, ip, exc_info=True)
            return False
        log.warning("rate_limit database error, allowing action=%s ip=%s", action, ip, exc_info=True)
        return True


def rate_limit(action: str, limit: int = 10, window_seconds: int = 300, *, fail_closed: bool = False):
    """View decorator: limit action frequency per IP; on excess, fall back to the referrer or home page."""

    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            ip = get_client_ip()
            if not check_and_record_rate_limit(action, ip, limit, window_seconds, fail_closed=fail_closed):
                flash(
                    _("Too many attempts, please try again in %(min)s minutes", min=max(1, window_seconds // 60)),
                    "warning",
                )
                return redirect(safe_redirect_path(request.referrer) or url_for("blog.index"))
            return f(*args, **kwargs)

        return decorated

    return decorator
