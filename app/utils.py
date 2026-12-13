"""General utility functions."""

import os
import re
import uuid

import nh3
from PIL import Image, ImageFile, ImageSequence
from werkzeug.utils import secure_filename

# -- HTML sanitization (allowlist) --------------------------------
# allowed tags
ALLOWED_TAGS = {
    "p",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "a",
    "img",
    "strong",
    "em",
    "b",
    "i",
    "u",
    "s",
    "del",
    "ins",
    "sub",
    "sup",
    "ul",
    "ol",
    "li",
    "blockquote",
    "pre",
    "code",
    "br",
    "hr",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
    "caption",
    "span",
    "div",
    "section",
    "article",
    "header",
    "footer",
    "video",
    "audio",
    "source",
    "track",
}

# allowed attributes
ALLOWED_ATTRS = {
    "a": {"href", "title", "target"},
    "img": {"src", "alt", "title", "width", "height"},
    "code": {"class"},
    "span": {"class", "style"},
    "div": {"class", "style"},
    "pre": {"class"},
    "table": {"class", "border"},
    "th": {"class", "colspan", "rowspan"},
    "td": {"class", "colspan", "rowspan"},
    "p": {"class", "style"},
    "h1": {"class"},
    "h2": {"class"},
    "h3": {"class"},
    "h4": {"class"},
    "h5": {"class"},
    "h6": {"class"},
    "blockquote": {"class"},
    "video": {"src", "controls", "width", "height", "class", "style", "poster", "preload"},
    "audio": {"src", "controls", "class", "style", "preload"},
    "source": {"src", "type"},
    "track": {"src", "kind", "srclang", "label", "default"},
}

# URL protocol allowlist (prevent javascript: data: etc.)
ALLOWED_URL_SCHEMES = {"http", "https", "mailto"}


def sanitize_html(raw_html: str) -> str:
    """Sanitize HTML, removing XSS vectors (script/iframe/on* events/javascript: etc.)"""
    if not raw_html:
        return ""
    return nh3.clean(
        raw_html,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRS,
        url_schemes=ALLOWED_URL_SCHEMES,
        strip_comments=True,
        link_rel="noopener noreferrer nofollow",
    )


def strip_html(raw_html: str, max_len: int | None = 220) -> str:
    """Strip HTML tags and extract a plain-text summary; max_len=None means no truncation."""
    if not raw_html:
        return ""
    text = nh3.clean(raw_html, tags=set())
    text = text.replace("&nbsp;", " ").replace("&lt;", "<").replace("&gt;", ">")
    text = text.replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")
    text = re.sub(r"\s+", " ", text).strip()
    if max_len is not None and len(text) > max_len:
        return text[:max_len] + "..."
    return text


def configure_pillow(max_pixels: int = 50_000_000):
    """Configure Pillow safety parameters; called once at app startup"""
    Image.MAX_IMAGE_PIXELS = max_pixels
    ImageFile.LOAD_TRUNCATED_IMAGES = False  # False is stricter; corrupt images raise directly


class ImageProcessError(ValueError):
    """Image processing was actively rejected (e.g. GIF frame limit exceeded); the message can be shown directly to the user."""

    def __init__(self, message: str):
        # the user-facing message is stored explicitly as an attribute; responses take only this value and never expose internal exception details
        self.user_message = message
        super().__init__(message)


def process_and_save_image(
    file_storage,
    save_path: str,
    ext: str,
    max_width: int = 1200,
    quality: int = 85,
    gif_max_frames: int = 200,
    gif_max_frame_height: int = 10000,
    gif_max_total_pixels: int = 120_000_000,
) -> None:
    """Open an uploaded image, scale proportionally when needed, and save to save_path in the requested format."""
    with Image.open(file_storage) as image:
        ext_lower = ext.lower()

        if ext_lower == "gif":
            _save_gif(image, save_path, max_width, gif_max_frames, gif_max_frame_height, gif_max_total_pixels)
            return

        resized: Image.Image = image
        if image.width > max_width:
            ratio = max_width / image.width
            new_height = int(image.height * ratio)
            resized = image.resize((max_width, new_height), Image.Resampling.LANCZOS)
        try:
            if ext_lower in ("jpg", "jpeg"):
                target = resized.convert("RGB") if resized.mode in ("RGBA", "P", "LA") else resized
                try:
                    target.save(save_path, "JPEG", quality=quality, optimize=True)
                finally:
                    if target is not resized:
                        target.close()
            elif ext_lower == "png":
                resized.save(save_path, "PNG", optimize=True)
            else:
                resized.save(save_path)
        finally:
            if resized is not image:
                resized.close()


def _save_gif(
    image: Image.Image,
    save_path: str,
    max_width: int,
    max_frames: int,
    max_frame_height: int,
    max_total_pixels: int,
) -> None:
    """Save a GIF preserving animation frames, per-frame durations, and loop count; scale each frame proportionally when too wide"""
    n_frames = getattr(image, "n_frames", 1)
    if n_frames > max_frames:
        raise ImageProcessError(
            f"GIF frame count {n_frames} exceeds the limit {max_frames}; please compress it before uploading"
        )
    # iteration mutates image.info, so the loop count must be read before traversal
    loop = image.info.get("loop", 0)
    durations: list[int] = []
    scaled: list[Image.Image] = []
    total_pixels = 0
    for frame in ImageSequence.Iterator(image):
        copied = None
        resized = None
        try:
            if frame.height > max_frame_height:
                raise ImageProcessError(
                    f"GIF frame height {frame.height} exceeds the limit {max_frame_height}; please compress it before uploading"
                )
            durations.append(int(frame.info.get("duration") or 0))
            source = frame
            if frame.width > max_width:
                ratio = max_width / frame.width
                resized = frame.resize((max_width, int(frame.height * ratio)), Image.Resampling.LANCZOS)
                source = resized
            total_pixels += source.width * source.height
            if total_pixels > max_total_pixels:
                raise ImageProcessError(
                    f"GIF total pixels {total_pixels} exceed the limit {max_total_pixels}; please compress it before uploading"
                )
            copied = source.copy()
            scaled.append(copied)
        finally:
            if resized is not None:
                resized.close()
    if not scaled:
        return
    try:
        scaled[0].save(
            save_path,
            "GIF",
            save_all=True,
            append_images=scaled[1:],
            optimize=True,
            duration=durations,
            loop=loop,
        )
    finally:
        for frame in scaled:
            frame.close()


def process_and_resize_logo(
    file_storage,
    save_path: str,
    ext: str,
    max_edge: int = 400,
    quality: int = 90,
) -> None:
    """Open a Logo image, scale proportionally so the long edge does not exceed max_edge, and save in the given format."""
    image: Image.Image = Image.open(file_storage)
    image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)

    ext_lower = ext.lower()
    if ext_lower in ("jpg", "jpeg"):
        if image.mode in ("RGBA", "P", "LA"):
            image = image.convert("RGB")
        image.save(save_path, "JPEG", quality=quality, optimize=True)
    elif ext_lower == "png":
        image.save(save_path, "PNG", optimize=True)
    else:
        image.save(save_path)


def build_safe_filename(original_filename: str, base_name_max_len: int = 100) -> str:
    """Generate a safe and unique filename: {uuid}_{base}.{ext}"""
    if "." not in original_filename:
        raise ValueError("filename has no extension")
    ext = original_filename.rsplit(".", 1)[1].lower()
    base = secure_filename(original_filename)
    if base:
        base = os.path.splitext(base)[0]
    if not base:
        base = uuid.uuid4().hex
    if len(base) > base_name_max_len:
        base = base[:base_name_max_len]
    return f"{uuid.uuid4().hex}_{base}.{ext}"


def project_root() -> str:
    """Return the absolute project root path (the parent directory of app/)"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def restore_isolated_marker_path() -> str:
    """Return the persistent restore-isolation marker path.

    The marker survives process restarts after a failed rollback and is removed only after a
    successful restore, preventing a half-restored database from serving traffic again.
    """
    return os.path.join(project_root(), "backups", ".restore_isolated")


# upload root (project-root uploads/, separate from built-in static/): banner = carousel images, image = article inline images / Logo / avatar / background
UPLOAD_CATEGORIES = ("banner", "image")


def uploads_root() -> str:
    """Return the absolute path of the project-root uploads/ directory, creating it automatically"""
    path = os.path.join(project_root(), "uploads")
    os.makedirs(path, exist_ok=True)
    return path


def upload_dir(category: str = "image", subdir: str = "") -> str:
    """Return an upload category directory, creating it as needed."""
    if category not in UPLOAD_CATEGORIES:
        raise ValueError(f"invalid upload category: {category}")
    parts = [uploads_root(), category]
    if subdir:
        parts.append(subdir.strip("/\\"))
    path = os.path.join(*parts)
    os.makedirs(path, exist_ok=True)
    return path


# upload URL prefixes: both the new /uploads/ and legacy /static/ are recognized; URLs carry no query string
_UPLOAD_URL_PREFIXES = (
    ("/uploads/banner/", "banner"),
    ("/uploads/image/", "image"),
    ("/static/banner/", "banner"),
    ("/static/uploads/", "image"),
)
_UPLOAD_URL_RE = re.compile(r"/(?:uploads/(?:banner|image)|static/(?:banner|uploads))/[^\"'\s<>?]+")


def collect_upload_urls(html: str) -> set[str]:
    """Extract uploaded-image URL sets from HTML content (both old and new paths recognized)"""
    if not html:
        return set()
    return set(_UPLOAD_URL_RE.findall(html))


def _parse_upload_url(url: str | None) -> tuple[str, str] | None:
    """Parse a site-relative upload URL into (category, relative_path), or None.

    Absolute external URLs are rejected even if their path contains an upload prefix; their
    images must never be deleted as local files.
    """
    if not url or not url.startswith("/"):
        return None
    for prefix, category in _UPLOAD_URL_PREFIXES:
        if url.startswith(prefix):
            rel = url[len(prefix) :].split("?", 1)[0]
            return category, rel
    return None


def upload_url_variants(url: str) -> list[str]:
    """Return all legacy/new URL variants of one uploaded file for reference checks."""
    parsed = _parse_upload_url(url)
    if not parsed:
        return [url] if url else []
    category, rel = parsed
    return [prefix + rel for prefix, cat in _UPLOAD_URL_PREFIXES if cat == category]


def remove_uploaded_file(url: str | None) -> bool:
    """Delete an uploaded file after path-safety checks; return False when absent."""
    parsed = _parse_upload_url(url)
    if not parsed:
        return False
    category, rel = parsed
    upload_root = os.path.abspath(upload_dir(category))
    abs_path = os.path.abspath(os.path.join(upload_root, rel))
    if not abs_path.startswith(upload_root + os.sep):
        return False
    try:
        if os.path.isfile(abs_path):
            os.remove(abs_path)
            return True
    except OSError:
        pass
    return False


def to_abs_url_path(abs_path: str) -> str:
    """Convert an absolute path inside the project to a URL path (/uploads/... or /static/...)"""
    root = project_root().replace("\\", "/")
    path = abs_path.replace("\\", "/")
    if path.startswith(root):
        return path[len(root) :]
    return path


def migrate_legacy_upload_dirs() -> list[str]:
    """Move legacy static upload directories into uploads/ once.

    Skip a destination that already contains files; never overwrite or merge it automatically.
    """
    moved: list[str] = []
    for old_name, category in (("banner", "banner"), ("uploads", "image")):
        old = os.path.join(project_root(), "static", old_name)
        new = upload_dir(category)
        if not os.path.isdir(old):
            continue
        if os.path.isdir(new) and os.listdir(new):
            continue
        if os.path.isdir(new):
            os.rmdir(new)
        os.rename(old, new)
        moved.append(f"upload directory migrated: {os.path.join('static', old_name)} -> uploads/{category}")
    return moved


# -- whether site assets exist (upload files may be missing after cross-machine restore) --
def asset_url_exists(url: str | None) -> bool:
    """Check whether a local site asset exists; external URLs are assumed valid."""
    if not url:
        return False
    if url.startswith(("http://", "https://")):
        return True
    parsed = _parse_upload_url(url)
    if parsed:
        category, rel = parsed
        upload_root = os.path.abspath(upload_dir(category))
        abs_path = os.path.abspath(os.path.join(upload_root, rel))
        if not abs_path.startswith(upload_root + os.sep):
            return False
        return os.path.isfile(abs_path)
    if "/static/" in url:
        rel = url.split("/static/", 1)[1]
    elif url.startswith("static/"):
        rel = url[len("static/") :]
    else:
        return False
    static_root = os.path.abspath(os.path.join(project_root(), "static"))
    abs_path = os.path.abspath(os.path.join(static_root, rel.split("?", 1)[0]))
    if not abs_path.startswith(static_root + os.sep):
        return False
    return os.path.isfile(abs_path)
