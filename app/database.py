"""Database initialization and single-row config read/write."""

import os
import re
from collections.abc import Callable

from flask import current_app
from sqlalchemy.exc import IntegrityError, OperationalError

from app.extensions import db, log
from app.timeutil import to_utc_str, utc_now_str
from config import SCHEMA_VERSION


def wait_for_database(max_wait: int = 90, interval: float = 3.0) -> None:
    """Wait for MySQL connectivity before startup; SQLite succeeds immediately."""
    import time

    if db.engine.dialect.name != "mysql":
        return

    deadline = time.monotonic() + max_wait
    attempt = 0
    while True:
        attempt += 1
        try:
            db.session.execute(db.text("SELECT 1"))
            db.session.commit()
            if attempt > 1:
                log.info("MySQL connection ready (succeeded on probe %d)", attempt)
            return
        except Exception as e:
            db.session.rollback()
            if time.monotonic() >= deadline:
                log.error("timed out waiting for MySQL to become ready (%ss): %s", max_wait, e)
                raise
            log.warning("MySQL not ready yet, retrying in %.0fs (probe %d): %s", interval, attempt, e)
            time.sleep(interval)


def init_db() -> list[str]:
    """Create tables and run lightweight migrations.

    Return failed step names so the caller can enter maintenance mode. Orphan-row cleanup
    is hygiene-only: its failure is logged as a warning and is not included in the result.
    """
    from app import models  # noqa: F401

    try:
        db.create_all()
    except OperationalError as e:
        if "already exists" not in str(e).lower():
            raise
        db.create_all()
    failures: list[str] = []
    for step in (
        _migrate_schema_version,
        _migrate_admin,
        _migrate_article,
        _migrate_banner,
        _migrate_missing_indexes,
        _migrate_login_attempt,
        _migrate_site_setting_feed_switches,
        _migrate_single_row_dedupe,
    ):
        try:
            step()
        except Exception as e:
            failures.append(step.__name__)
            log.error("lightweight migration %s failed: %s", step.__name__, e, exc_info=True)
    try:
        _migrate_orphan_rows()
    except Exception as e:
        log.warning("dangling-row cleanup failed, will retry on next startup: %s", e, exc_info=True)
    _drop_legacy_mail_setting()
    return failures


def _migrate_schema_version():
    """Rebuild the schema_version table: v1 single-row structure -> v2 history table (version primary key, with note)."""
    try:
        inspector = db.inspect(db.engine)
        if "schema_version" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("schema_version")}
        if "id" not in cols and "note" in cols:
            return  # already the v2 history structure
        # table-rename syntax differs by engine: MySQL uses RENAME TABLE, SQLite uses ALTER TABLE ... RENAME TO
        with db.engine.begin() as conn:
            old_rows = conn.execute(db.text("SELECT version, applied_time FROM schema_version ORDER BY id ASC")).all()
            if db.engine.dialect.name == "mysql":
                conn.execute(db.text("RENAME TABLE schema_version TO schema_version_v1_legacy"))
            else:
                conn.execute(db.text("ALTER TABLE schema_version RENAME TO schema_version_v1_legacy"))
        db.metadata.tables["schema_version"].create(db.engine)
        ver = None
        with db.engine.begin() as conn:
            if old_rows:
                ver = str(old_rows[-1][0])
                if ver.isdigit():
                    ver = _LEGACY_INT_VERSIONS.get(int(ver), ver)
                conn.execute(
                    db.text("INSERT INTO schema_version (version, applied_time, note) VALUES (:v, :t, :n)"),
                    {
                        "v": ver,
                        "t": old_rows[-1][1] or "",
                        "n": "rebuilt from the development-era single-row structure",
                    },
                )
            conn.execute(db.text("DROP TABLE schema_version_v1_legacy"))
        log.info(
            "schema_version rebuilt from the development-era single-row structure into a history table (%s)",
            f"v{ver}" if ver else "no stamp",
        )
    except Exception:
        raise


def _migrate_admin():
    """Lightweight migration: backfill email / token_version columns for the legacy admin table (idempotent)."""
    try:
        inspector = db.inspect(db.engine)
        if "admin" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("admin")}
        with db.engine.begin() as conn:
            if "email" not in cols:
                conn.execute(db.text("ALTER TABLE admin ADD COLUMN email VARCHAR(200) NOT NULL DEFAULT ''"))
            if "token_version" not in cols:
                conn.execute(db.text("ALTER TABLE admin ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0"))
    except Exception:
        raise


def _migrate_article():
    """Compatible with old tables: backfill is_pinned / SEO description / keywords columns for article, avoiding a 500 on the home page with old databases."""
    try:
        inspector = db.inspect(db.engine)
        if "article" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("article")}
        with db.engine.begin() as conn:
            if "is_pinned" not in cols:
                conn.execute(db.text("ALTER TABLE article ADD COLUMN is_pinned BOOLEAN NOT NULL DEFAULT 0"))
            if "seo_description" not in cols:
                conn.execute(db.text("ALTER TABLE article ADD COLUMN seo_description VARCHAR(300) NOT NULL DEFAULT ''"))
            if "seo_keywords" not in cols:
                conn.execute(db.text("ALTER TABLE article ADD COLUMN seo_keywords VARCHAR(300) NOT NULL DEFAULT ''"))
    except Exception:
        raise


def _migrate_banner():
    """Add banner is_active/update_time columns to legacy tables."""
    try:
        inspector = db.inspect(db.engine)
        if "banner" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("banner")}
        with db.engine.begin() as conn:
            if "is_active" not in cols:
                conn.execute(db.text("ALTER TABLE banner ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1"))
            if "update_time" not in cols:
                conn.execute(db.text("ALTER TABLE banner ADD COLUMN update_time VARCHAR(50) NULL"))
    except Exception:
        raise


def _migrate_login_attempt():
    """Add login_attempt.update_time to legacy tables."""
    try:
        inspector = db.inspect(db.engine)
        if "login_attempt" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("login_attempt")}
        if "update_time" not in cols:
            with db.engine.begin() as conn:
                conn.execute(db.text("ALTER TABLE login_attempt ADD COLUMN update_time VARCHAR(50) NULL"))
    except Exception:
        raise


def _migrate_site_setting_feed_switches():
    """Backfill feed-toggle columns for the legacy site_setting table (idempotent)."""
    try:
        inspector = db.inspect(db.engine)
        if "site_setting" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("site_setting")}
        with db.engine.begin() as conn:
            if "rss_enabled" not in cols:
                conn.execute(db.text("ALTER TABLE site_setting ADD COLUMN rss_enabled BOOLEAN NOT NULL DEFAULT 1"))
            if "atom_enabled" not in cols:
                conn.execute(db.text("ALTER TABLE site_setting ADD COLUMN atom_enabled BOOLEAN NOT NULL DEFAULT 1"))
    except Exception:
        raise


def _migrate_site_config_split():
    """Split legacy site_config into the three config tables and drop it after verification.

    Read/copy, row-count verification and DROP all use the same connection/transaction.
    A restored legacy backup is the authoritative state, so its values overwrite residual
    rows in the new tables.
    """
    inspector = db.inspect(db.engine)
    if "site_config" not in inspector.get_table_names():
        return  # fresh database or migration already completed
    old_cols = {c["name"] for c in inspector.get_columns("site_config")}

    def _int_or(raw, default):
        """The old-database mail_port may be an empty string/non-numeric (very old VARCHAR schema): fall back to the default when int conversion fails."""
        try:
            return int(raw)
        except (TypeError, ValueError):
            return default

    with db.engine.begin() as conn:
        row = conn.execute(db.text("SELECT * FROM site_config ORDER BY id LIMIT 1")).mappings().first()
        if row is not None:

            def val(col, default):
                v = row[col] if col in old_cols else default
                return default if v is None else v

            conn.execute(db.text("DELETE FROM site_setting"))
            conn.execute(db.text("DELETE FROM about_profile"))
            conn.execute(
                db.text(
                    "INSERT INTO site_setting "
                    "(id, site_name, favicon_path, logo_path, bg_style, bg_custom, comments_enabled, sidebar_style) "
                    "VALUES (1, :site_name, :favicon_path, :logo_path, :bg_style, :bg_custom, "
                    ":comments_enabled, :sidebar_style)"
                ),
                {
                    "site_name": val("site_name", "My Blog"),
                    "favicon_path": val("favicon_path", "static/favicon.ico"),
                    "logo_path": val("logo_path", ""),
                    "bg_style": val("bg_style", "bg1"),
                    "bg_custom": val("bg_custom", ""),
                    "comments_enabled": 1 if val("comments_enabled", True) else 0,
                    "sidebar_style": val("sidebar_style", "book"),
                },
            )
            smtp = {
                "mail_host": val("mail_host", ""),
                "mail_port": _int_or(val("mail_port", 587), 587),
                "mail_user": val("mail_user", ""),
                "mail_password": val("mail_password", ""),
                "mail_from": val("mail_from", ""),
                "mail_use_ssl": 1 if val("mail_use_ssl", False) else 0,
                "mail_use_tls": 1 if val("mail_use_tls", True) else 0,
            }
            if conn.execute(db.text("SELECT COUNT(*) FROM system_settings")).scalar():
                conn.execute(
                    db.text(
                        "UPDATE system_settings SET mail_host=:mail_host, mail_port=:mail_port, "
                        "mail_user=:mail_user, mail_password=:mail_password, mail_from=:mail_from, "
                        "mail_use_ssl=:mail_use_ssl, mail_use_tls=:mail_use_tls"
                    ),
                    smtp,
                )
            else:
                conn.execute(
                    db.text(
                        "INSERT INTO system_settings "
                        "(id, mail_host, mail_port, mail_user, mail_password, mail_from, mail_use_ssl, mail_use_tls) "
                        "VALUES (1, :mail_host, :mail_port, :mail_user, :mail_password, :mail_from, "
                        ":mail_use_ssl, :mail_use_tls)"
                    ),
                    smtp,
                )
            conn.execute(
                db.text(
                    "INSERT INTO about_profile "
                    "(id, about_avatar, about_bio, about_email, about_github, about_homepage, about_nickname) "
                    "VALUES (1, :about_avatar, :about_bio, :about_email, :about_github, "
                    ":about_homepage, :about_nickname)"
                ),
                {
                    "about_avatar": val("about_avatar", ""),
                    "about_bio": val("about_bio", ""),
                    "about_email": val("about_email", ""),
                    "about_github": val("about_github", ""),
                    "about_homepage": val("about_homepage", ""),
                    "about_nickname": val("about_nickname", ""),
                },
            )
            for table in ("site_setting", "about_profile", "system_settings"):
                cnt = conn.execute(db.text(f"SELECT COUNT(*) FROM {table}")).scalar()
                if cnt != 1:
                    raise RuntimeError(f"{table} migration verification failed: expected 1 row, found {cnt}")
        conn.execute(db.text("DROP TABLE site_config"))
    log.info("site_config split-migrated into the current config tables; old table dropped")


def _migrate_utc_time_and_system_settings():
    """v1.4.0: time columns unified to UTC strings (idempotent). The legacy mail_setting has already been cleaned by startup migration."""
    from app.models import (
        Article,
        Banner,
        Category,
        Comment,
        LoginAttempt,
        RateLimit,
        Reply,
        SchemaVersion,
        VoteLog,
    )

    columns_by_model = (
        (Category, ("create_time",)),
        (Article, ("create_time", "update_time")),
        (Comment, ("create_time",)),
        (Reply, ("create_time",)),
        (Banner, ("create_time", "update_time")),
        (VoteLog, ("create_time",)),
        (LoginAttempt, ("update_time",)),
        (RateLimit, ("create_time",)),
        (SchemaVersion, ("applied_time",)),
    )
    inspector = db.inspect(db.engine)
    tables = set(inspector.get_table_names())
    for model, columns in columns_by_model:
        if model.__tablename__ not in tables:
            continue
        for row in db.session.scalars(db.select(model)).all():
            for column in columns:
                raw = getattr(row, column, None)
                if raw:
                    converted = to_utc_str(str(raw))
                    if converted != raw:
                        setattr(row, column, converted)
    db.session.commit()

    log.info("time columns unified to UTC")


def _drop_legacy_mail_setting():
    """Copy and verify legacy mail settings, then drop mail_setting."""
    try:
        inspector = db.inspect(db.engine)
        tables = set(inspector.get_table_names())
    except Exception as e:
        log.warning("failed to inspect legacy mail_setting: %s", e)
        return
    if "mail_setting" not in tables:
        return

    def _drop():
        try:
            with db.engine.begin() as conn:
                conn.execute(db.text("DROP TABLE mail_setting"))
            log.info("legacy mail_setting table dropped")
        except Exception as e:
            log.warning("failed to drop legacy mail_setting table: %s", e)

    def _legacy_port():
        try:
            return int(legacy["mail_port"])
        except (TypeError, ValueError):
            return 587

    try:
        with db.engine.connect() as conn:
            legacy = conn.execute(db.text("SELECT * FROM mail_setting ORDER BY id LIMIT 1")).mappings().first()
    except Exception as e:
        log.warning("failed to read legacy mail_setting, keeping the old table: %s", e)
        return
    if legacy is None:
        _drop()
        return
    try:
        setting = get_or_create_system_setting()
    except Exception as e:
        db.session.rollback()
        log.warning("failed to read system_settings, keeping the old table: %s", e)
        return
    if (setting.mail_host or "").strip():
        _drop()
        return
    try:
        setting.mail_host = legacy["mail_host"] or ""
        setting.mail_port = _legacy_port()
        setting.mail_user = legacy["mail_user"] or ""
        setting.mail_password = legacy["mail_password"] or ""
        setting.mail_from = legacy["mail_from"] or ""
        setting.mail_use_ssl = bool(legacy["mail_use_ssl"])
        setting.mail_use_tls = bool(legacy["mail_use_tls"])
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        log.warning("failed to copy legacy mail_setting into system_settings, keeping the old table: %s", e)
        return
    try:
        saved = get_system_setting()
        matched = (
            saved is not None
            and (saved.mail_host or "") == (legacy["mail_host"] or "")
            and int(saved.mail_port or 0) == _legacy_port()
            and (saved.mail_user or "") == (legacy["mail_user"] or "")
            and (saved.mail_password or "") == (legacy["mail_password"] or "")
            and (saved.mail_from or "") == (legacy["mail_from"] or "")
            and bool(saved.mail_use_ssl) == bool(legacy["mail_use_ssl"])
            and bool(saved.mail_use_tls) == bool(legacy["mail_use_tls"])
        )
    except Exception as e:
        db.session.rollback()
        log.warning("read-back verification of legacy mail_setting failed, keeping the old table: %s", e)
        return
    if not matched:
        log.warning("system_settings read-back differs from the old table, keeping the legacy mail_setting table")
        return
    _drop()


# baseline version for old databases without version rows
SCHEMA_VERSION_BASELINE = "1.3.5"

# release -> (description, migration function); migration functions must be idempotent
_SCHEMA_MIGRATIONS: dict[str, tuple[str, Callable[[], None]]] = {
    "1.3.6": (
        "Split site config table: site_config -> site_setting / about_profile / system_settings",
        _migrate_site_config_split,
    ),
    "1.4.0": ("Unify time to UTC, add system_settings and merge mail config", _migrate_utc_time_and_system_settings),
}

# map integer sequence numbers written during development to real release numbers
_LEGACY_INT_VERSIONS = {1: SCHEMA_VERSION_BASELINE, 2: "1.3.6"}


def _version_key(version: str) -> tuple[int, ...]:
    """Convert a release number to a comparable tuple: "1.3.6" -> (1, 3, 6)."""
    parts = []
    for seg in str(version).strip().lstrip("vV").split("."):
        m = re.match(r"\d+", seg)
        parts.append(int(m.group()) if m else 0)
    return tuple(parts)


def schema_version_cmp(a: str, b: str) -> int:
    """Compare two release numbers: a newer -> 1, equal -> 0, a older -> -1. Missing segments are padded with 0."""
    ka, kb = list(_version_key(a)), list(_version_key(b))
    n = max(len(ka), len(kb))
    ka.extend([0] * (n - len(ka)))
    kb.extend([0] * (n - len(kb)))
    return (ka > kb) - (ka < kb)


def get_schema_version() -> str | None:
    """Return the current database schema version (the highest semantic version row in the history table); None if no rows."""
    from app.models import SchemaVersion

    inspector = db.inspect(db.engine)
    if "schema_version" not in inspector.get_table_names():
        return None
    versions = [str(r[0]) for r in db.session.execute(db.select(SchemaVersion.version)).all()]
    if not versions:
        return None
    max_ver = max(versions, key=_version_key)
    # compatible with internal integer sequence numbers written during this framework's development (only old dev databases may have them,
    # including the case where a SQLite TEXT-affinity column reads int as "2")
    return _LEGACY_INT_VERSIONS.get(int(max_ver), max_ver) if max_ver.isdigit() else max_ver


def _stamp_schema_version(version: str, note: str = "") -> None:
    """Idempotently stamp a row into the history table; on concurrent conflict, rollback and defer to the record in the database."""
    from app.models import SchemaVersion

    try:
        now = utc_now_str()
        inspector = db.inspect(db.engine)
        if "schema_version" not in inspector.get_table_names():
            from app import models  # noqa: F401

            SchemaVersion.__table__.create(db.engine)
        row = db.session.get(SchemaVersion, version)
        if row is None:
            db.session.add(SchemaVersion(version=version, applied_time=now, note=note))
        else:
            row.applied_time = now  # type: ignore[assignment]
            row.note = note  # type: ignore[assignment]
        db.session.commit()
    except IntegrityError:
        db.session.rollback()


def sync_schema_version() -> str | None:
    """Ensure a schema-version row exists and return the current version; infer it for old databases."""

    try:
        current = get_schema_version()
    except Exception as e:
        log.warning("sync_schema_version: read failed: %s", e)
        return None
    if current is not None:
        return current
    inspector = db.inspect(db.engine)
    initial = SCHEMA_VERSION_BASELINE if "site_config" in inspector.get_table_names() else SCHEMA_VERSION
    _stamp_schema_version(initial, "initial version inferred when version management went live")
    log.info(
        "schema version management initialized: database version v%s, program version v%s", initial, SCHEMA_VERSION
    )
    return initial


def pending_schema_migrations(current: str | None = None, quiet: bool = False) -> list[tuple[str, str]]:
    """Return pending (version, description) migrations ascending; warn and return empty when the DB is newer."""
    if current is None:
        current = sync_schema_version()
    if current is None:
        return []
    if schema_version_cmp(current, SCHEMA_VERSION) > 0:
        if not quiet:
            log.warning(
                "database schema version (v%s) is higher than program version (v%s); please upgrade the program first, skipping migration",
                current,
                SCHEMA_VERSION,
            )
        return []
    cur, target = _version_key(current), _version_key(SCHEMA_VERSION)
    return [
        (v, desc)
        for v, (desc, _) in sorted(_SCHEMA_MIGRATIONS.items(), key=lambda item: _version_key(item[0]))
        if cur < _version_key(v) <= target
    ]


_MIGRATION_LOCK_NAME = "microblog_schema_migration"


def _acquire_migration_lock(timeout: int = 60):
    """Hold a MySQL named migration lock until release; return None for other databases.

    The returned connection owns the lock. The caller must pass it to
    _release_migration_lock in a finally block; closing it also releases the lock.
    """
    if db.engine.dialect.name != "mysql":
        return None
    conn = db.engine.connect()
    acquired = conn.execute(
        db.text("SELECT GET_LOCK(:name, :timeout)"),
        {"name": _MIGRATION_LOCK_NAME, "timeout": timeout},
    ).scalar()
    if acquired != 1:
        conn.close()
        raise RuntimeError(
            f"schema migration lock not acquired within {timeout}s; another migration may be in progress"
        )
    return conn


def _release_migration_lock(conn) -> None:
    try:
        conn.execute(db.text("SELECT RELEASE_LOCK(:name)"), {"name": _MIGRATION_LOCK_NAME})
    except Exception:
        log.warning(
            "failed to release the schema migration lock (it is also released automatically when the connection is recycled)",
            exc_info=True,
        )
    finally:
        conn.close()


def run_schema_migrations() -> list[tuple[str, str]]:
    """Apply pending migrations, stamping each successful version; return applied versions.

    Each version is stamped immediately after its migration succeeds, so a later failure
    does not cause completed steps to rerun on the next startup or manual retry.
    """
    lock_conn = _acquire_migration_lock()
    try:
        applied: list[tuple[str, str]] = []
        for version, desc in pending_schema_migrations():
            log.info("applying schema migration v%s: %s", version, desc)
            _SCHEMA_MIGRATIONS[version][1]()
            _stamp_schema_version(version, desc)
            applied.append((version, desc))
        return applied
    finally:
        if lock_conn is not None:
            _release_migration_lock(lock_conn)


def ensure_admin_exists():
    """Create the initial admin when the table is empty and BLOG_INIT_ADMIN_PWD is set."""
    from werkzeug.security import generate_password_hash

    from app.models import Admin

    admin_user = os.environ.get("BLOG_INIT_ADMIN_USER") or current_app.config.get("INIT_ADMIN_USERNAME", "admin")
    admin_pwd = os.environ.get("BLOG_INIT_ADMIN_PWD") or current_app.config.get("INIT_ADMIN_PASSWORD", "")

    try:
        count = db.session.scalar(db.select(db.func.count(Admin.id)))
    except Exception as e:
        log.warning("ensure_admin_exists: query failed, table may not be created yet: %s", e)
        return

    if count and count > 0:
        return  # admin already exists

    if not admin_pwd:
        log.info(
            "The admin table is empty and BLOG_INIT_ADMIN_PWD is not set, skipping auto-creation;"
            "visit /admin/setup to create an admin (or set that env var and restart to auto-create)."
        )
        return

    hashed = generate_password_hash(admin_pwd)
    db.session.add(Admin(username=admin_user, password=hashed))
    try:
        db.session.commit()
    except IntegrityError:
        # under concurrency another process may have committed the same account first; recheck and skip
        db.session.rollback()
        existing = db.session.scalar(db.select(db.func.count(Admin.id)))
        if existing and existing > 0:
            log.info("initial admin already created by another process, skipping: %s", admin_user)
            return
        raise
    log.info("initial admin account created: %s", admin_user)


def ensure_default_settings():
    """Ensure each of the three single-row config tables has one default row."""
    from app.models import AboutProfile, SiteSetting, SystemSetting

    for model, defaults in (
        (SiteSetting, {"site_name": "My Blog", "favicon_path": "static/favicon.ico"}),
        (AboutProfile, {}),
        (SystemSetting, {}),
    ):
        try:
            cnt = db.session.scalar(db.select(db.func.count(model.id)))
        except Exception as e:
            log.warning("ensure_default_settings: query failed: %s", e)
            return
        if cnt == 0:
            db.session.add(model(id=1, **defaults))
            try:
                db.session.commit()
            except IntegrityError:
                # under concurrency another process may have inserted first; recheck and skip
                db.session.rollback()
                if not db.session.scalar(db.select(db.func.count(model.id))):
                    raise


def _migrate_missing_indexes():
    """Backfill missing indexes for existing databases according to the models (idempotent)."""
    try:
        inspector = db.inspect(db.engine)
        tables = set(inspector.get_table_names())
    except Exception as e:
        log.warning("index-backfill migration could not read table info: %s", e)
        return
    for table in db.metadata.sorted_tables:
        if table.name not in tables:
            continue
        try:
            known = {idx["name"] for idx in inspector.get_indexes(table.name)}
        except Exception as e:
            log.warning("failed to read indexes of %s: %s", table.name, e)
            continue
        for index in table.indexes:
            if not index.name or index.name in known:
                continue
            columns = ", ".join(column.name for column in index.columns)
            try:
                with db.engine.begin() as conn:
                    conn.execute(db.text(f"CREATE INDEX {index.name} ON {table.name} ({columns})"))
                known.add(index.name)
                log.info("created index %s on %s(%s)", index.name, table.name, columns)
            except Exception as e:
                log.warning("failed to create index %s on %s: %s", index.name, table.name, e)


def _migrate_orphan_rows():
    """Delete comments, replies and votes whose parent rows no longer exist."""
    statements = (
        "DELETE FROM comment WHERE article_id IS NOT NULL AND article_id NOT IN (SELECT id FROM article)",
        "DELETE FROM reply WHERE comment_id IS NOT NULL AND comment_id NOT IN (SELECT id FROM comment)",
        "DELETE FROM vote_log WHERE article_id IS NOT NULL AND article_id NOT IN (SELECT id FROM article)",
    )
    with db.engine.begin() as conn:
        for stmt in statements:
            conn.execute(db.text(stmt))


def _migrate_single_row_dedupe():
    """Keep the lowest-id row in each single-row config table."""
    for table in ("site_setting", "about_profile", "system_settings"):
        with db.engine.begin() as conn:
            cnt = conn.execute(db.text(f"SELECT COUNT(*) FROM {table}")).scalar()
            if not cnt or cnt <= 1:
                continue
            keep_id = conn.execute(db.text(f"SELECT MIN(id) FROM {table}")).scalar()
            conn.execute(db.text(f"DELETE FROM {table} WHERE id != :keep"), {"keep": keep_id})
            log.warning("single-row config table %s has %d rows; kept the earliest row", table, cnt)


def _get_single_row(model):
    """Read a config row by id=1, falling back to the only row for legacy databases."""
    row = db.session.get(model, 1)
    if row is None:
        row = db.session.scalars(db.select(model).order_by(model.id).limit(1)).first()
    return row


def get_site_setting():
    """Read the site-settings row (site_setting table)."""
    from app.models import SiteSetting

    return _get_single_row(SiteSetting)


def get_about_profile():
    """Read the about-me profile row (about_profile table)."""
    from app.models import AboutProfile

    return _get_single_row(AboutProfile)


def get_system_setting():
    """Read the system-settings row (system_settings table)."""
    from app.models import SystemSetting

    return _get_single_row(SystemSetting)


def _get_or_create_single_row(model, **defaults):
    """Read or create and commit the default config row."""
    row = _get_single_row(model)
    if row is not None:
        return row
    try:
        row = model(id=1, **defaults)
        db.session.add(row)
        db.session.commit()
    except IntegrityError:
        # under concurrency another process may have inserted first; recheck and reuse that row
        db.session.rollback()
        row = _get_single_row(model)
        if row is None:
            raise
    return row


def get_or_create_site_setting():
    """Read the site-settings row, creating the default row when missing."""
    from app.models import SiteSetting

    return _get_or_create_single_row(SiteSetting, site_name="My Blog", favicon_path="static/favicon.ico")


def get_or_create_about_profile():
    """Read the about-me profile row, creating the default row when missing."""
    from app.models import AboutProfile

    return _get_or_create_single_row(AboutProfile)


def get_or_create_system_setting():
    """Read the system-settings row, creating the default row when missing."""
    from app.models import SystemSetting

    return _get_or_create_single_row(SystemSetting)
