"""Blog query layer -- based on SQLAlchemy ORM."""

import math
from typing import Any

from sqlalchemy import func, or_, select

from app.extensions import db
from app.models import Article, Category, Comment, Reply
from app.settings import display_timezone
from app.timeutil import year_month
from app.utils import sanitize_html, strip_html


def get_categories_with_count():
    """Get all categories + published article count (for the sidebar/navigation)"""
    rows = db.session.execute(
        select(
            Category.id,
            Category.cat_name,
            Category.tag_text,
            Category.create_time,
            func.count(Article.id).label("art_count"),
        )
        .outerjoin(Article, (Category.id == Article.category_id) & (Article.status == "publish"))
        .group_by(Category.id)
        .order_by(Category.id.desc())
    ).all()
    return rows


def get_article_list(page: int, limit: int, cid: int | None = None):
    """Return published articles for one page, optionally filtered by category as (items, total_pages, page)."""
    base_filter = Article.status == "publish"
    if cid:
        base_filter = db.and_(base_filter, Article.category_id == cid)

    total = db.session.scalar(select(func.count(Article.id)).where(base_filter)) or 0
    total_page = max(math.ceil(total / limit) if limit > 0 else 1, 1)
    page = min(max(page, 1), total_page)
    offset = (page - 1) * limit

    comment_count = (
        select(func.count(Comment.id))
        .where(Comment.article_id == Article.id)
        .correlate(Article)
        .scalar_subquery()
        .label("comment_num")
    )

    rows = db.session.execute(
        select(Article, comment_count)
        .where(base_filter)
        .order_by(Article.is_pinned.desc(), Article.create_time.desc())
        .offset(offset)
        .limit(limit)
    ).all()

    articles = []
    for art, comment_num in rows:
        art.comment_num = comment_num or 0
        art.brief = strip_html(art.content)
        articles.append(art)

    return articles, total_page, page


def get_article_comments(aid: int, newest_first: bool = False):
    """Return comments with grouped replies, avoiding N+1 queries; newest_first controls ordering."""
    order_by = Comment.create_time.desc() if newest_first else Comment.create_time
    comments = db.session.scalars(select(Comment).where(Comment.article_id == aid).order_by(order_by)).all()
    if not comments:
        return []

    # fetch all replies in one query, then group by comment_id to avoid querying replies one by one
    replies = db.session.scalars(
        select(Reply).where(Reply.comment_id.in_([c.id for c in comments])).order_by(Reply.create_time)
    ).all()
    reply_map: dict[Any, list[Reply]] = {}
    for r in replies:
        reply_map.setdefault(r.comment_id, []).append(r)
    for c in comments:
        c.reply_list = reply_map.get(c.id, [])

    return comments


def get_article_detail(aid: int):
    """Return an article and its comments; sanitized HTML is stored on safe_content, not the mapped column."""
    article = db.session.get(Article, aid)
    if not article:
        return None, []

    # sanitize HTML output, store the result in the non-mapped attribute safe_content, do not write back to the content column
    article.safe_content = sanitize_html(article.content)  # type: ignore[arg-type]

    return article, get_article_comments(aid)


def search_articles(keyword: str, page: int, limit: int):
    """Search published title/body text with escaped LIKE wildcards and pagination."""
    base_filter = db.and_(
        Article.status == "publish",
        or_(
            Article.title.contains(keyword, autoescape=True),
            Article.content.contains(keyword, autoescape=True),
        ),
    )
    total = db.session.scalar(select(func.count(Article.id)).where(base_filter)) or 0
    total_page = max(math.ceil(total / limit) if limit > 0 else 1, 1)
    page = min(max(page, 1), total_page)
    articles = db.session.scalars(
        select(Article).where(base_filter).order_by(Article.create_time.desc()).offset((page - 1) * limit).limit(limit)
    ).all()
    for art in articles:
        art.brief = strip_html(art.content)  # type: ignore[arg-type]
    return articles, total_page, total, page


def get_recent_articles(limit: int = 20):
    """Get recently published articles (for the RSS/Atom feed)"""
    return db.session.scalars(
        select(Article).where(Article.status == "publish").order_by(Article.create_time.desc()).limit(limit)
    ).all()


def get_sidebar_tree():
    """Build category and archive navigation data in one published-article query."""
    rows = db.session.execute(
        select(Article.id, Article.title, Article.category_id, Article.create_time)
        .where(Article.status == "publish")
        .order_by(Article.create_time.desc())
    ).all()

    category_map = {}
    archive_map = {}
    tz_name = display_timezone()
    for aid, title, cid, ctime in rows:
        if cid is not None:
            category_map.setdefault(cid, []).append((aid, title))
        year, month = year_month(ctime, tz_name)
        if year is None:
            continue
        archive_map.setdefault(year, {}).setdefault(month, []).append((aid, title))

    archive = []
    for year in sorted(archive_map, reverse=True):
        months_map = archive_map[year]
        months = [
            {"month": m, "count": len(items), "articles": items}
            for m, items in sorted(months_map.items(), reverse=True)
        ]
        archive.append({"year": year, "count": sum(x["count"] for x in months), "months": months})

    return category_map, archive
