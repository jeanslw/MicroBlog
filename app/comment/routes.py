"""Comment blueprint for likes, comments and replies."""

from flask import flash, redirect, request, url_for
from flask_babel import _
from sqlalchemy.exc import IntegrityError

from app.comment import comment_bp
from app.extensions import db, flash_form_errors, get_client_ip, log, rate_limit, safe_redirect_path
from app.forms import CommentForm, ReplyForm
from app.models import Article, Comment, Reply, VoteLog
from app.timeutil import utc_now_str

USERNAME_MAX_LEN = 50
COMMENT_MAX_LEN = 2000
REPLY_MAX_LEN = 2000


def _normalize_username(raw: str) -> str:
    """Normalize a username: strip + truncate + default to guest when empty"""
    if not raw:
        return "Guest"
    return (raw.strip() or "Guest")[:USERNAME_MAX_LEN]


def _comments_enabled() -> bool:
    """Whether the master comment switch is on (site_setting.comments_enabled, default on when unset)."""
    from app.database import get_site_setting

    site = get_site_setting()
    return True if site is None or site.comments_enabled is None else bool(site.comments_enabled)


def _vote_return_to(aid: int) -> str:
    """Redirect target after liking: return next when next is valid (site-relative path), otherwise go to the article detail page"""
    return safe_redirect_path(request.form.get("next")) or url_for("blog.article_detail", aid=aid)


@comment_bp.route("/vote/<int:aid>", methods=["POST"])
@rate_limit("vote", limit=20, window_seconds=300)
def vote(aid):
    """Like an article: verify the article exists and is published, dedupe by IP+article to prevent spam"""
    article = db.session.get(Article, aid)
    if not article or article.status != "publish":
        flash(_("Article does not exist or is not published"), "warning")
        return redirect(_vote_return_to(aid))

    ip = get_client_ip()
    existing = db.session.scalar(db.select(VoteLog).where(VoteLog.article_id == aid, VoteLog.ip == ip))
    if existing:
        flash(_("You have already liked this article"), "info")
        return redirect(_vote_return_to(aid))

    now = utc_now_str()
    try:
        db.session.add(VoteLog(article_id=aid, ip=ip, create_time=now))
        # atomic UPDATE: increment on the database side to avoid a lost-update race on read-modify-write
        db.session.execute(
            db.text("UPDATE article SET vote_num = COALESCE(vote_num, 0) + 1 WHERE id = :aid"),
            {"aid": aid},
        )
        db.session.commit()
    except IntegrityError:
        # concurrent requests insert at the same time, triggering a UNIQUE(article_id, ip) conflict
        db.session.rollback()
        flash(_("You have already liked this article"), "info")
        return redirect(_vote_return_to(aid))
    flash(_("Liked successfully"), "success")
    return redirect(_vote_return_to(aid))


@comment_bp.route("/comment/add/<int:aid>", methods=["POST"])
@rate_limit("comment", limit=10, window_seconds=300)
def add_comment(aid):
    article = db.session.get(Article, aid)
    if not article or article.status != "publish":
        flash(_("Article does not exist or is not published"), "warning")
        return redirect(url_for("blog.index"))

    if not _comments_enabled():
        flash(_("Comments are disabled"), "warning")
        return redirect(url_for("blog.article_detail", aid=aid))

    form = CommentForm()
    if not form.validate_on_submit():
        flash_form_errors(form)
        return redirect(url_for("blog.article_detail", aid=aid))

    now = utc_now_str()
    comment = Comment(
        article_id=aid,
        username=_normalize_username(form.username.data),
        content=form.content.data[:COMMENT_MAX_LEN],
        create_time=now,
    )
    db.session.add(comment)
    try:
        db.session.commit()
    except Exception:
        # consistent with vote / article_del: must rollback after an exception, otherwise the Session is in a pending-rollback state
        db.session.rollback()
        log.error("failed to post comment aid=%s", aid, exc_info=True)
        flash(_("Failed to post the comment; please try again later"), "danger")
        return redirect(url_for("blog.article_detail", aid=aid))
    flash(_("Comment posted successfully"), "success")
    return redirect(url_for("blog.article_detail", aid=aid))


@comment_bp.route("/reply/add/<int:aid>/<int:cid>", methods=["POST"])
@rate_limit("reply", limit=10, window_seconds=300)
def add_reply(aid, cid):
    """Reply to a comment: verify the article is published + the comment exists and is linked"""
    article = db.session.get(Article, aid)
    if not article or article.status != "publish":
        flash(_("Article does not exist or is not published"), "warning")
        return redirect(url_for("blog.index"))

    comment = db.session.get(Comment, cid)
    if not comment or comment.article_id != aid:
        flash(_("Comment does not exist"), "warning")
        return redirect(url_for("blog.article_detail", aid=aid))

    if not _comments_enabled():
        flash(_("Comments are disabled"), "warning")
        return redirect(url_for("blog.article_detail", aid=aid))

    form = ReplyForm()
    if not form.validate_on_submit():
        flash_form_errors(form)
        return redirect(url_for("blog.article_detail", aid=aid))

    now = utc_now_str()
    reply = Reply(
        comment_id=cid,
        username=_normalize_username(form.username.data),
        content=form.content.data[:REPLY_MAX_LEN],
        create_time=now,
    )
    db.session.add(reply)
    try:
        db.session.commit()
    except Exception:
        # same as above: must rollback after an exception, and show the failure hint to the visitor so content loss is not silent
        db.session.rollback()
        log.error("failed to post reply aid=%s cid=%s", aid, cid, exc_info=True)
        flash(_("Reply failed; please try again later"), "danger")
        return redirect(url_for("blog.article_detail", aid=aid))
    flash(_("Reply posted successfully"), "success")
    return redirect(url_for("blog.article_detail", aid=aid))
