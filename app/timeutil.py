"""Time and timezone utilities: the database stores UTC ISO strings uniformly; the display layer converts by configured timezone."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
LEGACY_FORMAT = "%Y-%m-%d %H:%M:%S"
LEGACY_TIMEZONE = "Asia/Shanghai"
DEFAULT_TIMEZONE = "UTC"
BROWSER_TZ_COOKIE = "blog_tz"
BACKUP_STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
LOG_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S"

TIMEZONE_CHOICES = (
    ("UTC", "Coordinated Universal Time"),
    ("Asia/Shanghai", "China - Shanghai"),
    ("Asia/Hong_Kong", "China - Hong Kong"),
    ("Asia/Taipei", "China - Taipei"),
    ("Asia/Tokyo", "Japan - Tokyo"),
    ("Asia/Seoul", "South Korea - Seoul"),
    ("Asia/Singapore", "Singapore"),
    ("Asia/Bangkok", "Thailand - Bangkok"),
    ("Asia/Jakarta", "Indonesia - Jakarta"),
    ("Asia/Manila", "Philippines - Manila"),
    ("Asia/Kuala_Lumpur", "Malaysia - Kuala Lumpur"),
    ("Asia/Ho_Chi_Minh", "Vietnam - Ho Chi Minh City"),
    ("Asia/Kolkata", "India - Kolkata"),
    ("Asia/Dubai", "UAE - Dubai"),
    ("Asia/Riyadh", "Saudi Arabia - Riyadh"),
    ("Asia/Tehran", "Iran - Tehran"),
    ("Asia/Jerusalem", "Israel - Jerusalem"),
    ("Europe/London", "UK - London"),
    ("Europe/Dublin", "Ireland - Dublin"),
    ("Europe/Paris", "France - Paris"),
    ("Europe/Berlin", "Germany - Berlin"),
    ("Europe/Madrid", "Spain - Madrid"),
    ("Europe/Rome", "Italy - Rome"),
    ("Europe/Amsterdam", "Netherlands - Amsterdam"),
    ("Europe/Zurich", "Switzerland - Zurich"),
    ("Europe/Stockholm", "Sweden - Stockholm"),
    ("Europe/Moscow", "Russia - Moscow"),
    ("Europe/Istanbul", "Turkey - Istanbul"),
    ("Europe/Lisbon", "Portugal - Lisbon"),
    ("Africa/Cairo", "Egypt - Cairo"),
    ("Africa/Nairobi", "Kenya - Nairobi"),
    ("Africa/Johannesburg", "South Africa - Johannesburg"),
    ("America/New_York", "USA - New York"),
    ("America/Chicago", "USA - Chicago"),
    ("America/Denver", "USA - Denver"),
    ("America/Los_Angeles", "USA - Los Angeles"),
    ("America/Toronto", "Canada - Toronto"),
    ("America/Vancouver", "Canada - Vancouver"),
    ("America/Mexico_City", "Mexico - Mexico City"),
    ("America/Sao_Paulo", "Brazil - Sao Paulo"),
    ("America/Buenos_Aires", "Argentina - Buenos Aires"),
    ("America/Santiago", "Chile - Santiago"),
    ("Australia/Sydney", "Australia - Sydney"),
    ("Australia/Melbourne", "Australia - Melbourne"),
    ("Australia/Perth", "Australia - Perth"),
    ("Pacific/Auckland", "New Zealand - Auckland"),
    ("Pacific/Honolulu", "USA - Honolulu"),
    ("Pacific/Fiji", "Fiji"),
)


def zone(name):
    """Return the timezone object for an IANA name, falling back to the default timezone for invalid names."""
    try:
        return ZoneInfo(name or DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        try:
            return ZoneInfo(DEFAULT_TIMEZONE)
        except ZoneInfoNotFoundError:
            return UTC


def is_valid_timezone(name):
    """Return whether a timezone name is recognized by the IANA database."""
    try:
        ZoneInfo(name or "")
        return True
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return False


def utc_now():
    """Return the current UTC aware datetime."""
    return datetime.now(UTC)


def utc_now_str():
    """Return the database storage string for the current UTC time."""
    return utc_now().strftime(UTC_FORMAT)


def parse_stored_time(value):
    """Parse a database time string into a UTC aware datetime; return None for invalid values."""
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                dt = datetime.strptime(text, LEGACY_FORMAT)
            except (TypeError, ValueError):
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=zone(LEGACY_TIMEZONE))
    return dt.astimezone(UTC)


def to_utc_str(value):
    """Normalize a time string to a UTC storage string; empty returns empty, invalid values returned as-is."""
    text = str(value or "").strip()
    if not text:
        return ""
    dt = parse_stored_time(text)
    return dt.strftime(UTC_FORMAT) if dt is not None else text


def in_timezone(value, tz_name):
    """Convert a database time to an aware datetime in the given timezone; return None for invalid values."""
    dt = parse_stored_time(value)
    return dt.astimezone(zone(tz_name)) if dt is not None else None


def year_month(value, tz_name):
    """Return (year, month) of a database time in the given timezone; return (None, None) for invalid values."""
    local = in_timezone(value, tz_name)
    return (local.year, local.month) if local is not None else (None, None)


def from_epoch(seconds):
    """Convert epoch seconds to a UTC storage string."""
    return datetime.fromtimestamp(seconds, UTC).strftime(UTC_FORMAT)


def backup_stamp():
    """Return a compact UTC timestamp with milliseconds, used for backup filenames."""
    now = utc_now()
    return now.strftime(BACKUP_STAMP_FORMAT) + f"_{now.microsecond // 1000:03d}"
