"""Application config: selects config class by BLOG_ENV (see config_map), loaded via app.config.from_object()."""

import os
import secrets
import tempfile
import warnings
from typing import ClassVar
from urllib.parse import quote_plus

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_ENV_FILE = os.path.join(_BASE_DIR, "app.env")
LEGACY_ENV_FILE = os.path.join(_BASE_DIR, ".env")

try:
    from dotenv import load_dotenv

    # Process environment variables take precedence over file values
    if os.path.exists(APP_ENV_FILE):
        load_dotenv(APP_ENV_FILE)
    elif os.path.exists(LEGACY_ENV_FILE):
        load_dotenv(LEGACY_ENV_FILE)
        warnings.warn(
            "Legacy .env detected and loaded in compatibility mode. "
            "App-side config now uses app.env; run: mv .env app.env (Windows: Move-Item .env app.env).",
            stacklevel=2,
        )
except ImportError:
    for _env_path in (APP_ENV_FILE, LEGACY_ENV_FILE):
        if os.path.exists(_env_path):
            warnings.warn(
                f"{os.path.basename(_env_path)} found but python-dotenv is not installed; "
                "the file will not be loaded. Run pip install python-dotenv and restart.",
                stacklevel=2,
            )


def _env_bool(name: str, default: str = "false") -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        value = default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _normalize_trusted_host(entry: str) -> str:
    """Normalize a whitelist entry to a bare hostname; accepts full URL or bare domain."""
    from urllib.parse import urlsplit

    entry = entry.strip().lower()
    if "://" in entry:
        entry = urlsplit(entry).netloc or ""
    entry = entry.split("]", 1)[0] + "]" if entry.startswith("[") else entry.split(":", 1)[0]
    return entry


# Application version (SemVer)
APP_VERSION = "1.4.2"

# Database schema version; migration log in app/database.py, initial schema in MySQL/init.sql
SCHEMA_VERSION = "1.4.0"

PAGE_SIZE = int(os.environ.get("BLOG_PAGE_SIZE", "10"))

TITLE_MAX_LEN = 500
CAT_NAME_MAX_LEN = 60
SITE_NAME_MAX_LEN = 100
PASSWORD_MIN_LEN = 6
USERNAME_MAX_LEN = 50
COMMENT_MAX_LEN = 2000
REPLY_MAX_LEN = 2000

UPLOAD_ALLOWED_EXT = ("jpg", "jpeg", "png", "gif")
UPLOAD_ALLOWED_MIME = ("image/jpeg", "image/png", "image/gif")
UPLOAD_MAX_SIZE = 10 * 1024 * 1024
UPLOAD_BASE_NAME_LEN = 100
UPLOAD_MAX_WIDTH = 1200
BANNER_MAX_WIDTH = 1920
PIL_MAX_IMAGE_PIXELS = 50_000_000


# Secret key resolution priority: BLOG_SECRET_KEY > BLOG_SECRET_KEY_FILE > random (dev only)
INSECURE_DEFAULT_SECRET_KEYS = ("insecure-compose-default-key-CHANGE-ME-0123456789abcdef",)


def _read_secret_key_file(path: str) -> str:
    """Read secret key file (stripped); warn and return empty string on read failure."""
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError as exc:
        warnings.warn(
            f"BLOG_SECRET_KEY_FILE={path} could not be read ({exc}); ignored.",
            stacklevel=2,
        )
        return ""


def _resolve_secret_key() -> str:
    """Resolve the effective raw SECRET_KEY; return empty string when unconfigured (caller decides fallback)."""
    env_key = (os.environ.get("BLOG_SECRET_KEY") or "").strip()
    if env_key:
        return env_key
    return _read_secret_key_file((os.environ.get("BLOG_SECRET_KEY_FILE") or "").strip())


_RESOLVED_SECRET_KEY = _resolve_secret_key()


class Config:
    """Base config shared by all environments."""

    SECRET_KEY = _RESOLVED_SECRET_KEY or secrets.token_hex(32)
    DEBUG = _env_bool("BLOG_DEBUG", "false")
    TESTING = False

    # Canonical domain for absolute URLs (reset links, RSS, sitemap); falls back to request.host_url when empty
    CANONICAL_URL = (os.environ.get("BLOG_CANONICAL_URL") or "").rstrip("/")
    # Non-whitelist Host returns 400; empty means no check. Key name must not change to TRUSTED_HOSTS (consumed by Flask 3.1)
    HOST_WHITELIST: ClassVar[list[str]] = [
        h for h in (_normalize_trusted_host(x) for x in (os.environ.get("BLOG_TRUSTED_HOSTS") or "").split(",")) if h
    ]

    CSP_POLICY = (
        "default-src 'self'; "
        "img-src 'self' data: https:; "
        "media-src 'self' https:; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; "
        "font-src 'self' data:; "
        "frame-ancestors 'self'"
    )
    # Hotlink-protected static path prefixes; empty Referer and whitelist Host allowed, rest 403
    HOTLINK_PROTECTED_PREFIXES: ClassVar[tuple[str, ...]] = ("/uploads/banner/", "/uploads/image/")

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _env_bool("BLOG_COOKIE_SECURE", "false")
    # Converted to timedelta by app/__init__.py after from_object
    PERMANENT_SESSION_LIFETIME = int(os.environ.get("BLOG_SESSION_LIFETIME", "86400"))  # seconds

    SEND_FILE_MAX_AGE_DEFAULT = int(os.environ.get("BLOG_STATIC_MAX_AGE", "0"))
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # Flask overall request size limit

    # GIF frame count limit: frames loaded into memory one by one; excess rejected to prevent resource exhaustion
    GIF_MAX_FRAMES = int(os.environ.get("BLOG_GIF_MAX_FRAMES", "200"))
    # GIF single frame height limit: total pixel limit only constrains first frame; tall frames hold decode memory
    GIF_MAX_FRAME_HEIGHT = int(os.environ.get("BLOG_GIF_MAX_FRAME_HEIGHT", "10000"))
    # GIF cumulative pixel budget across all scaled frames; prevents per-frame copy memory exceeding worker limits
    GIF_MAX_TOTAL_PIXELS = int(os.environ.get("BLOG_GIF_MAX_TOTAL_PIXELS", "120000000"))

    LOG_DIR = os.environ.get("BLOG_LOG_DIR") or os.path.join(_BASE_DIR, "logs")
    LOG_MAX_BYTES = int(os.environ.get("BLOG_LOG_MAX_BYTES", str(10 * 1024 * 1024)))
    LOG_BACKUP_COUNT = int(os.environ.get("BLOG_LOG_BACKUP_COUNT", "5"))
    LOG_FORMAT = (os.environ.get("BLOG_LOG_FORMAT") or "auto").lower()  # auto | json | text
    LOG_LEVEL = (os.environ.get("BLOG_LOG_LEVEL") or "auto").upper()  # auto | DEBUG | INFO | WARNING | ERROR | CRITICAL
    SLOW_REQUEST_MS = int(os.environ.get("BLOG_SLOW_REQUEST_MS", "500"))  # ms, 0 = always warn
    SLOW_QUERY_MS = int(os.environ.get("BLOG_SLOW_QUERY_MS", "200"))  # ms, 0 = always log

    AUTO_SCHEMA_MIGRATE = _env_bool("BLOG_AUTO_MIGRATE", "true")  # false = manual mode
    ALLOW_SCHEMA_AHEAD = _env_bool(
        "BLOG_ALLOW_SCHEMA_AHEAD", "false"
    )  # reject startup when DB version > program version

    IS_PRODUCTION = False  # ProductionConfig overrides to True; gates production-only behavior (e.g. first-run setup)

    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = None  # Token does not expire
    WTF_I18N_ENABLED = False

    SEARCH_KEYWORD_MAX_LEN = 100

    BABEL_DEFAULT_LOCALE = "zh_CN"
    BABEL_TRANSLATION_DIRECTORIES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "translations")
    BABEL_LOCALES = ("zh_CN", "en")

    INIT_ADMIN_USERNAME = os.environ.get("BLOG_INIT_ADMIN_USER", "admin")
    INIT_ADMIN_PASSWORD = os.environ.get("BLOG_INIT_ADMIN_PWD", "")

    # First-run setup token: in production, /admin/setup requires this token; empty disables web setup
    SETUP_TOKEN = os.environ.get("BLOG_SETUP_TOKEN", "")

    PROXY_FIX_X_FOR = int(os.environ.get("BLOG_PROXY_XFOR", "0"))
    PROXY_FIX_X_PROTO = int(os.environ.get("BLOG_PROXY_XPROTO", "0"))
    PROXY_FIX_X_HOST = int(os.environ.get("BLOG_PROXY_XHOST", "0"))

    RESET_TOKEN_MAX_AGE = int(os.environ.get("BLOG_RESET_TOKEN_MAX_AGE", "1800"))  # seconds

    # Module-level constants declared here for app.config.from_object() collection
    APP_VERSION: ClassVar[str] = APP_VERSION
    PAGE_SIZE: ClassVar[int] = PAGE_SIZE
    UPLOAD_ALLOWED_EXT: ClassVar[tuple[str, ...]] = UPLOAD_ALLOWED_EXT
    UPLOAD_ALLOWED_MIME: ClassVar[tuple[str, ...]] = UPLOAD_ALLOWED_MIME
    UPLOAD_MAX_SIZE: ClassVar[int] = UPLOAD_MAX_SIZE
    UPLOAD_BASE_NAME_LEN: ClassVar[int] = UPLOAD_BASE_NAME_LEN
    UPLOAD_MAX_WIDTH: ClassVar[int] = UPLOAD_MAX_WIDTH
    BANNER_MAX_WIDTH: ClassVar[int] = BANNER_MAX_WIDTH
    PIL_MAX_IMAGE_PIXELS: ClassVar[int] = PIL_MAX_IMAGE_PIXELS


class DevelopmentConfig(Config):
    DEBUG = True
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # SQLALCHEMY_DATABASE_URI resolved by _resolve_db_uri_for_class below


class ProductionConfig(Config):
    DEBUG = False
    IS_PRODUCTION = True
    SESSION_COOKIE_SECURE = _env_bool("BLOG_COOKIE_SECURE", "true")
    SQLALCHEMY_TRACK_MODIFICATIONS = False


def _prepare_sqlite_dir(abs_path: str) -> str:
    """Ensure the SQLite database parent directory exists and is writable; return absolute db path."""
    directory = os.path.dirname(abs_path)
    if not directory:
        return abs_path
    try:
        os.makedirs(directory, exist_ok=True)
        # makedirs does not check writability of existing dirs; probe with an actual write
        with tempfile.NamedTemporaryFile(prefix=".sqlite_write_probe", dir=directory):
            pass
    except OSError as exc:
        raise RuntimeError(
            f"SQLite database directory unavailable: {directory} ({exc}). "
            "Serverless platforms (Vercel / AWS Lambda) have read-only code directories; only /tmp is writable. "
            "Cannot create database at default path data/microblog.db. Choose one:\n"
            "  1) Production: use external MySQL — set BLOG_DB_TYPE=mysql and BLOG_MYSQL_HOST / "
            "BLOG_MYSQL_USER / BLOG_MYSQL_PWD / BLOG_MYSQL_DB;\n"
            "  2) Demo only: set BLOG_SQLITE_PATH=/tmp/microblog.db (non-persistent; "
            "data lost on restart or scale-down; not shared across instances)."
        ) from exc
    return abs_path


def _resolve_db_uri_for_class(cls):
    """Resolve database connection URI and write into cls.SQLALCHEMY_DATABASE_URI and SQLALCHEMY_ENGINE_OPTIONS."""
    db_type = (os.environ.get("BLOG_DB_TYPE") or "sqlite").strip().lower()
    if db_type == "mysql":
        host = (os.environ.get("BLOG_MYSQL_HOST") or "").strip()
        user = (os.environ.get("BLOG_MYSQL_USER") or "").strip()
        pwd = os.environ.get("BLOG_MYSQL_PWD") or ""
        db_name = (os.environ.get("BLOG_MYSQL_DB") or "").strip()
        if not host or not user or not db_name:
            raise RuntimeError(
                "BLOG_DB_TYPE=mysql but required connection fields are missing; "
                "check BLOG_MYSQL_HOST / BLOG_MYSQL_USER / BLOG_MYSQL_DB environment variables."
            )
        # URL-encode username and password before concatenation: @ : / # ? in passwords break URI parsing
        cls.SQLALCHEMY_DATABASE_URI = (
            f"mysql+pymysql://{quote_plus(user)}:{quote_plus(pwd)}@{host}/{db_name}?charset=utf8mb4"
        )
        cls.SQLALCHEMY_ENGINE_OPTIONS = {
            "connect_args": {
                "init_command": "SET sql_mode='STRICT_TRANS_TABLES,NO_ENGINE_SUBSTITUTION'",
            },
        }
        return
    abs_path = _prepare_sqlite_dir(os.path.abspath(os.environ.get("BLOG_SQLITE_PATH") or "data/microblog.db"))
    cls.SQLALCHEMY_DATABASE_URI = "sqlite:///" + abs_path
    cls.SQLALCHEMY_ENGINE_OPTIONS = {}


_resolve_db_uri_for_class(DevelopmentConfig)
_resolve_db_uri_for_class(ProductionConfig)


class TestingConfig(Config):
    TESTING = True
    DEBUG = True
    WTF_CSRF_ENABLED = False  # Disable CSRF validation
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    HOST_WHITELIST: ClassVar[list[str]] = []
    CANONICAL_URL = ""


config_map = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
    "default": DevelopmentConfig,
}


def get_config():
    """Return config class by BLOG_ENV; raise on missing or insecure secret key in production."""
    env = os.environ.get("BLOG_ENV", "development").lower()
    cls = config_map.get(env, config_map["default"])
    if cls is ProductionConfig:
        if not _RESOLVED_SECRET_KEY:
            raise RuntimeError(
                "BLOG_SECRET_KEY environment variable (or BLOG_SECRET_KEY_FILE) must be set before starting in production. "
                'Generate: python -c "import secrets;print(secrets.token_hex(32))"'
            )
        if _RESOLVED_SECRET_KEY in INSECURE_DEFAULT_SECRET_KEYS:
            raise RuntimeError(
                "BLOG_SECRET_KEY is a publicly known default value; anyone can forge admin sessions. "
                'Set a random value: python -c "import secrets;print(secrets.token_hex(32))" '
                "(for container deployment, remove the env var and the entrypoint will auto-generate and persist a random key)"
            )
        if not cls.CANONICAL_URL or not cls.HOST_WHITELIST:
            raise RuntimeError(
                "BLOG_CANONICAL_URL and BLOG_TRUSTED_HOSTS must both be configured in production: "
                "the former fixes absolute links (password reset, RSS / sitemap / robots) to the canonical domain, "
                "the latter rejects forged Host headers to prevent Host header injection."
            )
    elif _RESOLVED_SECRET_KEY in INSECURE_DEFAULT_SECRET_KEYS:
        warnings.warn(
            "BLOG_SECRET_KEY is still the public default value; local debugging only. "
            "Set a random value for public deployment to prevent forged admin sessions.",
            stacklevel=2,
        )
    return cls
