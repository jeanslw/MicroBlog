"""Main blueprint: language switching, robots.txt, upload file serving and other generic routes."""

import os
from xml.sax.saxutils import escape as xml_escape

from flask import Response, abort, jsonify, redirect, request, send_file, session, url_for
from werkzeug.utils import safe_join

from app.extensions import db, external_url_for, safe_redirect_path
from app.main import main_bp
from app.timeutil import to_utc_str
from app.utils import UPLOAD_CATEGORIES, project_root


@main_bp.route("/uploads/<category>/<path:filename>")
def uploaded_file(category: str, filename: str):
    """Serve an uploaded banner/image path with safe_join and conditional responses."""
    if category not in UPLOAD_CATEGORIES:
        abort(404)
    directory = safe_join(project_root(), "uploads", category)
    if directory is None:
        abort(404)
    full_path = safe_join(directory, filename)
    if full_path is None or not os.path.isfile(full_path):
        abort(404)
    return send_file(full_path, conditional=True)


# legacy upload-URL compatibility: existing records still point to static/, 301 permanent redirect to the new uploads/ address
@main_bp.route("/static/banner/<path:filename>")
def legacy_static_banner(filename: str):
    return redirect(url_for("main.uploaded_file", category="banner", filename=filename), code=301)


@main_bp.route("/static/uploads/<path:filename>")
def legacy_static_uploads(filename: str):
    return redirect(url_for("main.uploaded_file", category="image", filename=filename), code=301)


@main_bp.route("/healthz")
def healthz():
    """Return 200 when the database is reachable, otherwise 503."""
    from sqlalchemy import text

    try:
        db.session.execute(text("SELECT 1"))
    except Exception:
        db.session.rollback()
        return jsonify(status="db unavailable"), 503
    return jsonify(status="ok"), 200


@main_bp.route("/set_lang/<lang>", methods=["POST"])
def set_lang(lang: str):
    """Switch the language and store it in the session"""
    if lang in ("zh_CN", "en"):
        session["lang"] = lang
    # prefer an explicit ?next=, then the referrer (both same-origin validated), finally fall back to the home page
    next_url = (
        safe_redirect_path(request.args.get("next")) or safe_redirect_path(request.referrer) or url_for("blog.index")
    )
    return redirect(next_url)


@main_bp.route("/robots.txt")
def robots():
    """A simple robots.txt (allow by default) + sitemap declaration"""
    sitemap_url = external_url_for("main.sitemap")
    body = "User-agent: *\nAllow: /\nSitemap: " + sitemap_url + "\n"
    return Response(body, mimetype="text/plain")


@main_bp.route("/sitemap.xml")
def sitemap():
    """Sitemap: home page / about me / each category / each published article."""
    from app.extensions import db
    from app.models import Article, Category

    pages = [
        {"loc": external_url_for("blog.index"), "lastmod": "", "priority": "1.0"},
        {"loc": external_url_for("blog.about"), "lastmod": "", "priority": "0.6"},
    ]
    for cat in db.session.scalars(db.select(Category).order_by(Category.id)).all():
        pages.append({"loc": external_url_for("blog.category", cid=cat.id), "lastmod": "", "priority": "0.5"})
    for art in db.session.scalars(
        db.select(Article).where(Article.status == "publish").order_by(Article.create_time.desc())
    ).all():
        pages.append(
            {
                "loc": external_url_for("blog.article_detail", aid=art.id),
                "lastmod": to_utc_str(art.update_time or art.create_time or ""),
                "priority": "0.8",
            }
        )

    lines = ['<?xml version="1.0" encoding="UTF-8"?>']
    lines.append('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')
    for p in pages:
        lines.append("  <url>")
        lines.append(f"    <loc>{xml_escape(p['loc'])}</loc>")
        if p["lastmod"]:
            lines.append(f"    <lastmod>{p['lastmod']}</lastmod>")
        lines.append(f"    <priority>{p['priority']}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")
    return Response("\n".join(lines), mimetype="application/xml")
