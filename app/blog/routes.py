"""Blog blueprint -- browse, publish, edit, and delete articles."""

import math
import re

from flask import Response, abort, current_app, flash, redirect, render_template, request, url_for
from flask_babel import _
from flask_login import current_user
from sqlalchemy import func, or_, update

from app.blog import blog_bp
from app.blog.queries import (
    get_article_comments,
    get_article_detail,
    get_article_list,
    get_recent_articles,
    get_sidebar_tree,
    search_articles,
)
from app.database import get_about_profile, get_site_setting
from app.extensions import admin_required, db, flash_form_errors, log
from app.forms import ArticleForm, CategoryForm
from app.models import Admin, Article, Category, Comment, Reply
from app.settings import feed_enabled
from app.timeutil import parse_stored_time, utc_now_str
from app.utils import asset_url_exists, collect_upload_urls, remove_uploaded_file, strip_html, upload_url_variants

TITLE_MAX_LEN = 500
# number of items per page in the admin list
ADMIN_PAGE_SIZE = 20
# absolute page-number cap: offset = (page-1)*page_size must stay within BIGINT range,
# otherwise MySQL reports 1690 and SQLite raises OverflowError, which ultimately becomes a 500
MAX_PAGE = 10**9


def _page_arg() -> int:
    """Read and constrain the ?page= parameter; the return value is always within [1, MAX_PAGE]."""
    return min(max(_safe_int(request.args.get("page", 1), 1), 1), MAX_PAGE)


def _clamp_page(page: int, total: int, page_size: int) -> tuple[int, int]:
    """Clamp the page number into [1, total_page] based on the total; returns (page, total_page)."""
    total_page = max(math.ceil(total / page_size), 1) if page_size > 0 else 1
    return min(page, total_page), total_page


def _safe_int(value, default=1):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _estimate_reading_stats(content: str):
    """Return (word_count, reading_minutes) using CJK character and Latin-word counts."""
    text = strip_html(content or "", max_len=None)
    if not text:
        return {"word_count": 0, "reading_minutes": 1}

    words = re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?|[\u4e00-\u9fff]", text)
    word_count = len(words)
    reading_minutes = max(1, (word_count + 299) // 300)
    return {"word_count": word_count, "reading_minutes": reading_minutes}


def _extract_toc(content: str):
    """Inject heading ids and return (content, toc_items) for h1-h3 headings."""
    items = []
    seen = set()
    counter = 0

    def _inject(match):
        nonlocal counter
        level = int(match.group(1))
        attrs = match.group(2) or ""
        inner = match.group(3)
        title = re.sub(r"\s+", " ", strip_html(inner)).strip()
        if not title:
            return match.group(0)
        existing = re.search(r'id\s*=\s*"([^"]+)"', attrs, flags=re.IGNORECASE)
        if existing:
            slug = existing.group(1)
        else:
            slug = re.sub(r"[^\w\- ]+", "", title.lower())
            slug = re.sub(r"\s+", "-", slug).strip("-")
            if not slug:
                counter += 1
                slug = f"section-{counter}"
            if slug in seen:
                counter += 1
                slug = f"{slug}-{counter}"
            attrs = attrs + ' id="' + slug + '"'
        seen.add(slug)
        items.append({"id": slug, "title": title, "level": level})
        return "<h" + str(level) + attrs + ">" + inner + "</h" + str(level) + ">"

    new_content = re.sub(
        # use a backreference for the closing tag: hardcoding [1-3] would misjudge and rewrite unpaired tags like <h2>x</h3>
        r"<h([1-3])([^>]*)>(.*?)</h\1>",
        _inject,
        content or "",
        flags=re.IGNORECASE | re.DOTALL,
    )
    return new_content, items


def _auto_seo(content, title, category):
    """Generate or preserve SEO description/keywords for an article form."""
    description = strip_html(content or "").strip()
    if len(description) > 160:
        description = description[:160]

    parts = []
    if category and getattr(category, "tag_text", ""):
        parts.append(category.tag_text.strip())
    if title:
        tokens = [t for t in re.split(r"[\s,，、;；/|｜·]+", title.strip()) if t]
        parts.extend(tokens)
    keywords = ", ".join(dict.fromkeys(parts))
    if len(keywords) > 300:
        keywords = keywords[:300]
    return description, keywords


@blog_bp.route("/")
def index():
    page_size = current_app.config["PAGE_SIZE"]
    articles, total_page, page = get_article_list(_page_arg(), page_size)
    category_map, archive = get_sidebar_tree()
    return render_template(
        "blog/index.html",
        articles=articles,
        page=page,
        total_page=total_page,
        category_map=category_map,
        archive=archive,
    )


@blog_bp.route("/category/<int:cid>")
def category(cid):
    page_size = current_app.config["PAGE_SIZE"]
    articles, total_page, page = get_article_list(_page_arg(), page_size, cid)
    category_map, archive = get_sidebar_tree()
    return render_template(
        "blog/index.html",
        articles=articles,
        page=page,
        total_page=total_page,
        category_map=category_map,
        archive=archive,
    )


@blog_bp.route("/article/<int:aid>")
def article_detail(aid):
    article, comments = get_article_detail(aid)
    if not article:
        flash(_("Article does not exist"), "warning")
        return redirect(url_for("blog.index"))
    # draft/non-published articles are only accessible to a logged-in admin; anonymous access is treated as non-existent
    if article.status != "publish" and not current_user.is_authenticated:
        flash(_("Article does not exist"), "warning")
        return redirect(url_for("blog.index"))
    reading_stats = _estimate_reading_stats(article.content)
    article.word_count = reading_stats["word_count"]
    article.reading_time = reading_stats["reading_minutes"]
    # store the TOC result in the non-mapped attribute rendered_content, do not write back to the content column
    article.rendered_content, article.toc = _extract_toc(article.safe_content)
    article.og_image = ""
    m = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', article.rendered_content or "")
    if m:
        article.og_image = m.group(1)
    about = get_about_profile()
    author_name = (about.about_nickname or "") if about else ""
    if not author_name:
        author_name = db.session.scalar(db.select(Admin.username).order_by(Admin.id).limit(1)) or ""
    category_map, archive = get_sidebar_tree()
    return render_template(
        "blog/detail.html",
        article=article,
        comments=comments,
        author_name=author_name,
        category_map=category_map,
        archive=archive,
    )


@blog_bp.route("/article/new", methods=["GET", "POST"])
@admin_required
def article_new():
    form = ArticleForm()
    form.category_id.choices = [(0, _("No category"))] + [
        (c.id, c.cat_name) for c in db.session.scalars(db.select(Category).order_by(Category.id.desc())).all()
    ]
    if form.validate_on_submit():
        now = utc_now_str()
        cid = form.category_id.data or None
        if cid == 0:
            cid = None
        category = db.session.get(Category, cid) if cid else None
        seo_desc = (form.seo_description.data or "").strip()
        seo_kw = (form.seo_keywords.data or "").strip()
        if not seo_desc or not seo_kw:
            auto_desc, auto_kw = _auto_seo(form.content.data, form.title.data, category)
            seo_desc = seo_desc or auto_desc
            seo_kw = seo_kw or auto_kw
        article = Article(
            title=form.title.data.strip(),
            content=form.content.data,  # save the raw text, sanitize on display
            status=form.status.data,
            category_id=cid,
            seo_description=seo_desc,
            seo_keywords=seo_kw,
            create_time=now,
            update_time=now,
        )
        db.session.add(article)
        db.session.commit()
        flash(_("Article saved successfully"), "success")
        return redirect(url_for("blog.index"))
    # the edit-page template does not render form.errors, so validation failures must be shown explicitly, otherwise it looks like 'clicked save but nothing happened'
    if request.method == "POST":
        flash_form_errors(form)
    return render_template("blog/edit.html", form=form, article=None)


@blog_bp.route("/article/edit/<int:aid>", methods=["GET", "POST"])
@admin_required
def article_edit(aid):
    article = db.session.get(Article, aid)
    if not article:
        flash(_("Article does not exist"), "warning")
        return redirect(url_for("blog.index"))
    form = ArticleForm(obj=article)
    form.category_id.choices = [(0, _("No category"))] + [
        (c.id, c.cat_name) for c in db.session.scalars(db.select(Category).order_by(Category.id.desc())).all()
    ]
    if form.validate_on_submit():
        now = utc_now_str()
        cid = form.category_id.data or None
        if cid == 0:
            cid = None
        category = db.session.get(Category, cid) if cid else None
        seo_desc = (form.seo_description.data or "").strip()
        seo_kw = (form.seo_keywords.data or "").strip()
        if not seo_desc or not seo_kw:
            auto_desc, auto_kw = _auto_seo(form.content.data, form.title.data, category)
            seo_desc = seo_desc or auto_desc
            seo_kw = seo_kw or auto_kw
        old_urls = collect_upload_urls(article.content)
        article.title = form.title.data.strip()
        article.content = form.content.data
        article.status = form.status.data
        article.category_id = cid
        article.seo_description = seo_desc
        article.seo_keywords = seo_kw
        article.update_time = now
        db.session.commit()
        try:
            _cleanup_removed_images(old_urls - collect_upload_urls(article.content))
        except Exception:
            db.session.rollback()
            log.warning("failed to clean up orphan images after editing article aid=%s", aid, exc_info=True)
        flash(_("Changes saved"), "success")
        return redirect(url_for("blog.article_detail", aid=aid))
    if request.method == "POST":
        flash_form_errors(form)
    return render_template("blog/edit.html", form=form, article=article)


@blog_bp.route("/article/pin/<int:aid>", methods=["POST"])
@admin_required
def article_pin(aid):
    article = db.session.get(Article, aid)
    if not article:
        flash(_("Article does not exist"), "warning")
        return redirect(url_for("blog.index"))
    article.is_pinned = not article.is_pinned
    article.update_time = utc_now_str()
    try:
        db.session.commit()
        flash(_("Article pin status updated"), "success")
    except Exception:
        db.session.rollback()
        log.error("failed to toggle article pin aid=%s", aid, exc_info=True)
        flash(_("Operation failed, please try again later"), "danger")
    return redirect(url_for("blog.article_detail", aid=aid))


@blog_bp.route("/article/del/<int:aid>", methods=["POST"])
@admin_required
def article_del(aid):
    """Delete an article + associated comments/replies/likes, transactional to avoid a half-deleted state"""
    try:
        article = db.session.get(Article, aid)
        if not article:
            flash(_("Article does not exist"), "warning")
            return redirect(url_for("blog.index"))
        # ORM cascade delete (comments -> replies via cascade="all, delete-orphan")
        db.session.execute(
            db.text("DELETE FROM vote_log WHERE article_id=:aid"),
            {"aid": aid},
        )
        old_urls = collect_upload_urls(article.content)
        db.session.delete(article)
        db.session.commit()
    except Exception:
        db.session.rollback()
        log.error("failed to delete article aid=%s", aid, exc_info=True)
        flash(_("Deletion failed, please try again later"), "danger")
        return redirect(url_for("blog.index"))
    # clean up images no longer referenced by any article; a failure here does not affect the already-committed delete, only logs
    try:
        _cleanup_removed_images(old_urls)
    except Exception:
        db.session.rollback()
        log.warning("failed to clean up orphan images after deleting article aid=%s", aid, exc_info=True)
    flash(_("Article has been deleted"), "success")
    return redirect(url_for("blog.index"))


def _cleanup_removed_images(urls: set[str]) -> None:
    """Delete uploaded images no longer referenced by article content, carousels, or site config (the caller handles collection and exception handling)."""
    from app.models import AboutProfile, Banner, SiteSetting

    for u in urls:
        # the same file can be written two ways with old and new prefixes (/uploads/image/x.jpg == /static/uploads/x.jpg),
        # reference checks must cover all variants, otherwise a missed match causes an in-use image to be wrongly deleted;
        # query each table separately; a cross-table OR can miss matches due to a Cartesian product on empty tables
        variants = upload_url_variants(u)
        checks = (
            [Article.content.contains(v, autoescape=True) for v in variants],
            [Banner.img_path.contains(v, autoescape=True) for v in variants],
            [
                col.contains(v, autoescape=True)
                for col in (SiteSetting.bg_custom, SiteSetting.logo_path, SiteSetting.favicon_path)
                for v in variants
            ],
            [AboutProfile.about_avatar.contains(v, autoescape=True) for v in variants],
        )
        if any(db.session.scalar(db.select(or_(*conds))) for conds in checks):
            continue
        remove_uploaded_file(u)


@blog_bp.route("/article/manage")
@admin_required
def article_manage():
    """Published-article management: list articles with status="publish", each providing comment-management / withdraw (->draft) and delete buttons."""
    page_size = current_app.config.get("ADMIN_PAGE_SIZE", ADMIN_PAGE_SIZE)
    base_filter = Article.status == "publish"
    total = db.session.scalar(db.select(func.count(Article.id)).where(base_filter)) or 0
    page, total_page = _clamp_page(_page_arg(), total, page_size)
    articles = db.session.scalars(
        db.select(Article)
        .where(base_filter)
        .order_by(Article.update_time.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    # comment count per article: one grouped query to avoid an N+1 of per-article counts
    comment_counts = dict(
        db.session.execute(db.select(Comment.article_id, func.count(Comment.id)).group_by(Comment.article_id)).all()
    )
    for art in articles:
        art.brief = strip_html(art.content)
        art.comment_num = comment_counts.get(art.id, 0)
    return render_template("blog/manage_articles.html", articles=articles, page=page, total_page=total_page)


@blog_bp.route("/article/recall/<int:aid>", methods=["POST"])
@admin_required
def article_recall(aid):
    """Withdraw a published article: change status back to "draft", the article goes into the drafts box."""
    article = db.session.get(Article, aid)
    if not article:
        flash(_("Article does not exist"), "warning")
        return redirect(url_for("blog.article_manage"))
    article.status = "draft"
    article.update_time = utc_now_str()
    try:
        db.session.commit()
        flash(_("Recalled to drafts"), "success")
    except Exception:
        db.session.rollback()
        log.error("failed to withdraw article aid=%s", aid, exc_info=True)
        flash(_("Recall failed, please try again later"), "danger")
    return redirect(url_for("blog.article_manage"))


@blog_bp.route("/drafts")
@admin_required
def drafts():
    page_size = current_app.config.get("ADMIN_PAGE_SIZE", ADMIN_PAGE_SIZE)
    base_filter = Article.status == "draft"
    total = db.session.scalar(db.select(func.count(Article.id)).where(base_filter)) or 0
    page, total_page = _clamp_page(_page_arg(), total, page_size)
    draft_list = db.session.scalars(
        db.select(Article)
        .where(base_filter)
        .order_by(Article.create_time.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    for art in draft_list:
        art.brief = strip_html(art.content)  # show a plain-text summary in the draft list, not the HTML source
    return render_template("blog/drafts.html", drafts=draft_list, page=page, total_page=total_page)


# -- comment management (admin) ------------------------------------
def _comment_redirect(aid):
    """Redirect target after deleting a comment/reply: go to the comment-management page of the article if it still exists, otherwise back to the article list"""
    if aid and db.session.get(Article, aid):
        return redirect(url_for("blog.comment_manage", aid=aid))
    return redirect(url_for("blog.article_manage"))


@blog_bp.route("/comment/manage/<int:aid>")
@admin_required
def comment_manage(aid):
    """Comment management: list all comments and replies for a given article (newest first), for the admin to delete one by one."""
    article = db.session.get(Article, aid)
    if not article:
        flash(_("Article does not exist"), "warning")
        return redirect(url_for("blog.article_manage"))
    comments = get_article_comments(aid, newest_first=True)
    return render_template("blog/manage_comments.html", article=article, comments=comments)


@blog_bp.route("/comment/del/<int:cid>", methods=["POST"])
@admin_required
def comment_del(cid):
    """Delete a comment: its replies are deleted together via ORM cascade (cascade="all, delete-orphan")"""
    comment = db.session.get(Comment, cid)
    if not comment:
        flash(_("Comment does not exist"), "warning")
        return redirect(url_for("blog.article_manage"))
    aid = comment.article_id
    try:
        db.session.delete(comment)
        db.session.commit()
        flash(_("Comment deleted"), "success")
    except Exception:
        db.session.rollback()
        log.error("failed to delete comment cid=%s", cid, exc_info=True)
        flash(_("Deletion failed, please try again later"), "danger")
    return _comment_redirect(aid)


@blog_bp.route("/reply/del/<int:rid>", methods=["POST"])
@admin_required
def reply_del(rid):
    """Delete a single reply (does not affect its parent comment)"""
    reply = db.session.get(Reply, rid)
    if not reply:
        flash(_("Comment does not exist"), "warning")
        return redirect(url_for("blog.article_manage"))
    owner = db.session.get(Comment, reply.comment_id) if reply.comment_id else None
    aid = owner.article_id if owner else None
    try:
        db.session.delete(reply)
        db.session.commit()
        flash(_("Reply deleted"), "success")
    except Exception:
        db.session.rollback()
        log.error("failed to delete reply rid=%s", rid, exc_info=True)
        flash(_("Deletion failed, please try again later"), "danger")
    return _comment_redirect(aid)


@blog_bp.route("/category/add", methods=["POST"])
@admin_required
def add_category():
    form = CategoryForm()
    if form.validate_on_submit():
        now = utc_now_str()
        cat = Category(
            cat_name=form.cat_name.data.strip(),
            tag_text=(form.tag_text.data or "").strip(),
            create_time=now,
        )
        db.session.add(cat)
        try:
            db.session.commit()
            flash(_("Category added successfully"), "success")
        except Exception:
            db.session.rollback()
            flash(_("Category name already exists"), "danger")
    else:
        flash_form_errors(form)
    return redirect(url_for("blog.index"))


@blog_bp.route("/category/del/<int:cid>", methods=["POST"])
@admin_required
def del_category(cid):
    """Delete a category (including its tags): articles under it revert to uncategorized."""
    cat = db.session.get(Category, cid)
    if cat is None:
        flash(_("Category not found"), "warning")
        return redirect(url_for("blog.index"))
    # unassign the articles first to avoid a foreign-key constraint failure
    db.session.execute(update(Article).where(Article.category_id == cid).values(category_id=None))
    db.session.delete(cat)
    try:
        db.session.commit()
        flash(_("Category deleted"), "success")
    except Exception:
        db.session.rollback()
        flash(_("Failed to delete category"), "danger")
    return redirect(url_for("blog.index"))


@blog_bp.route("/category/edit/<int:cid>", methods=["POST"])
@admin_required
def edit_category(cid):
    """Rename a category: articles are linked by category_id, so they follow the rename automatically without re-categorizing each one."""
    cat = db.session.get(Category, cid)
    if cat is None:
        flash(_("Category not found"), "warning")
        return redirect(url_for("blog.index"))
    form = CategoryForm()
    if form.validate_on_submit():
        new_name = (form.cat_name.data or "").strip()
        if not new_name:
            flash(_("Category name cannot be empty"), "danger")
            return redirect(url_for("blog.index"))
        cat.cat_name = new_name
        try:
            db.session.commit()
            flash(_("Category renamed successfully"), "success")
        except Exception:
            db.session.rollback()
            flash(_("Category name already exists"), "danger")
    else:
        flash_form_errors(form)
    return redirect(url_for("blog.index"))


# -- about me --------------------------------------------------------
@blog_bp.route("/about")
def about():
    """Public about-me page: shows the avatar/bio/email/GitHub/homepage filled in the admin About-me settings"""
    about = get_about_profile()
    avatar = (about.about_avatar or "") if about else ""
    # the avatar file does not migrate with the database backup: fall back to empty when the file is missing, rendering a placeholder icon instead of a broken image + alt text
    if not asset_url_exists(avatar):
        avatar = ""
    bio = (about.about_bio or "").strip() if about else ""
    email = (about.about_email or "").strip() if about else ""
    github = (about.about_github or "").strip() if about else ""
    homepage = (about.about_homepage or "").strip() if about else ""
    github_href = github if github.startswith(("http://", "https://")) else f"https://{github}"
    github_display = github.split("://", 1)[-1].rstrip("/") if github else ""
    homepage_href = homepage if homepage.startswith(("http://", "https://")) else f"https://{homepage}"
    homepage_display = homepage.split("://", 1)[-1].rstrip("/") if homepage else ""
    return render_template(
        "blog/about.html",
        about={
            "avatar": avatar,
            "bio": bio,
            "email": email,
            "github": github,
            "github_href": github_href if github else "",
            "github_display": github_display,
            "homepage": homepage,
            "homepage_href": homepage_href if homepage else "",
            "homepage_display": homepage_display,
        },
    )


# -- site search -----------------------------------------------------
@blog_bp.route("/search")
def search():
    """Search published articles by keyword (fuzzy match on title/body), supports pagination"""
    # truncate overly long keywords: the LIKE pattern length directly determines scan cost, and an overly long input is guaranteed to match nothing
    q = (request.args.get("q") or "").strip()[: current_app.config.get("SEARCH_KEYWORD_MAX_LEN", 100)]
    page = _page_arg()
    if not q:
        return render_template("blog/search.html", articles=[], page=1, total_page=1, q="", total=0)
    page_size = current_app.config["PAGE_SIZE"]
    articles, total_page, total, page = search_articles(q, page, page_size)
    return render_template("blog/search.html", articles=articles, page=page, total_page=total_page, q=q, total=total)


# -- RSS/Atom feeds -------------------------------------------------
def _build_feed():
    """Build a feed object from recent published articles and site settings."""
    from feedgen.feed import FeedGenerator

    articles = get_recent_articles()
    site = get_site_setting()
    site_name = (site.site_name or "Blog") if site else "Blog"
    # prefer the configured CANONICAL_URL to prevent Host-header injection from poisoning feed links
    base_url = (current_app.config.get("CANONICAL_URL") or request.host_url).rstrip("/")
    feed = FeedGenerator()
    feed.id(base_url)
    feed.title(site_name)
    feed.author({"name": site_name})
    feed.link(href=base_url, rel="alternate")
    feed.link(href=f"{base_url}/feed", rel="self")
    feed.language("zh-CN")
    feed.description(_("Subscribe to updates"))
    feed.subtitle(_("Subscribe to updates"))
    for art in articles:
        entry = feed.add_entry()
        entry.id(f"{base_url}/article/{art.id}")
        entry.title(art.title)
        entry.link(href=f"{base_url}/article/{art.id}")
        entry.summary(strip_html(art.content))
        published = parse_stored_time(art.create_time)
        if published:
            entry.published(published)
        updated = parse_stored_time(art.update_time)
        if updated:
            entry.updated(updated)
    return feed


@blog_bp.route("/feed")
def feed_atom():
    """Atom feed"""
    if not feed_enabled("atom"):
        abort(404)
    return Response(_build_feed().atom_str(pretty=True), mimetype="application/atom+xml")


@blog_bp.route("/rss")
def feed_rss():
    """RSS 2.0 feed"""
    if not feed_enabled("rss"):
        abort(404)
    return Response(_build_feed().rss_str(pretty=True), mimetype="application/rss+xml")
