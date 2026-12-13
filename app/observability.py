"""Observability components (zero third-party dependencies)."""

import json
import logging
import re
import time
import uuid
from contextvars import ContextVar

from flask import g, request
from sqlalchemy import event

from app.timeutil import LOG_TIME_FORMAT

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

REQUEST_ID_HEADER = "X-Request-ID"
# accept only controlled characters to prevent log injection
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")

_SQL_START_ATTR = "_blog_sql_start"
_SQL_MAX_LEN = 500  # truncation length for slow-SQL statements, avoiding log spam from huge IN lists


def get_request_id() -> str | None:
    """Get the request_id of the current context (None outside a request)."""
    return request_id_var.get()


def begin_request_id() -> str:
    """Reuse a valid upstream request ID or generate one and store it in the contextvar."""
    candidate = (request.headers.get(REQUEST_ID_HEADER) or "").strip()
    rid = candidate if _REQUEST_ID_RE.match(candidate) else uuid.uuid4().hex
    g._request_id = rid
    g._request_id_token = request_id_var.set(rid)
    return rid


def end_request_id() -> None:
    """Reset the request contextvar once per request."""
    token = getattr(g, "_request_id_token", None)
    if token is not None:
        g._request_id_token = None
        request_id_var.reset(token)


class RequestIdFilter(logging.Filter):
    """Attach a request_id field to every log record ("-" outside a request context)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "request_id", None):
            record.request_id = request_id_var.get() or "-"
        return True


def log_event(logger: logging.Logger, level: int, event: str, **fields) -> None:
    """Emit a structured log with fields passed via extra.log_fields, not concatenated into msg."""
    logger.log(level, event, extra={"log_fields": fields})


class JsonFormatter(logging.Formatter):
    """Single-line JSON format (for direct collection/parsing by ELK / Loki / CloudWatch)."""

    converter = time.gmtime

    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "ts": self.formatTime(record, LOG_TIME_FORMAT) + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "request_id": getattr(record, "request_id", "-"),
            "msg": record.getMessage(),
        }
        fields = getattr(record, "log_fields", None)
        if isinstance(fields, dict):
            payload.update({k: v for k, v in fields.items() if v is not None})
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    """Locally readable format: [UTC time] LEVEL [request_id] in logger: msg key=val ..."""

    converter = time.gmtime
    _FMT = "[%(asctime)s.%(msecs)03dZ] %(levelname)s [%(request_id)s] in %(name)s: %(message)s"

    def __init__(self) -> None:
        super().__init__(self._FMT, datefmt=LOG_TIME_FORMAT)

    def format(self, record: logging.LogRecord) -> str:
        if not getattr(record, "request_id", None):
            record.request_id = "-"
        fields = getattr(record, "log_fields", None)
        base = record.getMessage()
        if isinstance(fields, dict) and fields:
            suffix = " ".join(f"{k}={v}" for k, v in fields.items() if v is not None)
            base = f"{base} {suffix}" if suffix else base
        # temporarily replace msg/args to avoid multiple handlers repeatedly appending the field suffix
        saved_msg, saved_args = record.msg, record.args
        record.msg, record.args = base, ()
        try:
            return super().format(record)
        finally:
            record.msg, record.args = saved_msg, saved_args


def build_formatter(log_format: str, *, debug: bool, testing: bool) -> logging.Formatter:
    """Build the formatter from config; auto uses JSON in production and text in dev/test."""
    fmt = (log_format or "auto").lower()
    if fmt == "auto":
        fmt = "text" if (debug or testing) else "json"
    if fmt == "json":
        return JsonFormatter()
    return TextFormatter()


def register_slow_sql(engine, threshold_ms: int) -> None:
    """Attach an execution-duration probe to the engine (idempotent); statements over threshold are logged as WARNING to blog.slowsql."""
    if getattr(engine, "_blog_slow_sql_registered", False):
        return
    engine._blog_slow_sql_registered = True
    slow_logger = logging.getLogger("blog.slowsql")

    @event.listens_for(engine, "before_cursor_execute")
    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        conn.info[_SQL_START_ATTR] = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def _after_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        # only read, do not pop, allowing multiple listeners to coexist
        start = conn.info.get(_SQL_START_ATTR)
        if start is None:
            return
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        if elapsed_ms >= threshold_ms:
            compact_sql = " ".join(statement.split())[:_SQL_MAX_LEN]
            log_event(
                slow_logger,
                logging.WARNING,
                "slow_query",
                duration_ms=elapsed_ms,
                statement=compact_sql,
            )
