"""Banner blueprint -- carousel management (list/add/edit/delete)."""

import os

from flask import current_app, flash, redirect, render_template, request, url_for
from flask_babel import _

from app.banner import banner_bp
from app.extensions import admin_required, db, flash_form_errors, log, safe_url
from app.forms import BannerForm
from app.models import Banner
from app.timeutil import utc_now_str
from app.utils import (
    ImageProcessError,
    build_safe_filename,
    process_and_save_image,
    remove_uploaded_file,
    upload_dir,
)


@banner_bp.route("/")
@admin_required
def banner_list():
    banners = db.session.scalars(db.select(Banner).order_by(Banner.sort.desc())).all()
    return render_template("banner/banner_manage.html", banner_list=banners)


def _banner_add_result(form):
    """Create a Banner from an already-validated form.

    Returns (banner, None) on success, or (None, (message, category)) on failure.
    """
    img = form.banner_img.data
    if not img or not img.filename:
        return None, (_("Please select a banner image"), "danger")

    try:
        ext = img.filename.rsplit(".", 1)[1].lower()
    except (IndexError, AttributeError):
        return None, (_("Filename is missing its extension"), "danger")

    final_name = build_safe_filename(
        img.filename,
        base_name_max_len=current_app.config.get("UPLOAD_BASE_NAME_LEN", 100),
    )
    save_dir = upload_dir("banner")
    save_path = os.path.join(save_dir, final_name)

    # the FileSize validator has read the stream; reset to the start so PIL can still recognize it
    img.stream.seek(0)
    try:
        process_and_save_image(
            img.stream,
            save_path,
            ext,
            max_width=current_app.config.get("BANNER_MAX_WIDTH", 1920),
            gif_max_frames=current_app.config.get("GIF_MAX_FRAMES", 200),
            gif_max_frame_height=current_app.config.get("GIF_MAX_FRAME_HEIGHT", 10000),
            gif_max_total_pixels=current_app.config.get("GIF_MAX_TOTAL_PIXELS", 120_000_000),
        )
    except ImageProcessError as e:
        return None, (e.user_message, "danger")
    except Exception as e:
        log.error("Banner image processing failed: %s", e, exc_info=True)
        return None, (_("Image processing failed, please try again"), "danger")

    img_path = f"/uploads/banner/{final_name}"
    link = safe_url(form.link_url.data or "")[: current_app.config.get("LINK_MAX_LEN", 500)]
    title = (form.title.data or "").strip()[:100]
    desc = (form.desc_text.data or "").strip()[:200]
    sort_num = form.sort_num.data or 0
    now = utc_now_str()

    banner = Banner(
        img_path=img_path,
        link_url=link,
        title=title,
        desc_text=desc,
        sort=sort_num,
        create_time=now,
        update_time=now,
    )
    db.session.add(banner)
    db.session.commit()
    return banner, None


@banner_bp.route("/new", methods=["GET", "POST"])
@admin_required
def banner_new():
    """New carousel on a dedicated page (mirrors the article editor, no longer a modal)."""
    form = BannerForm()
    if form.validate_on_submit():
        banner, error = _banner_add_result(form)
        if banner is not None:
            flash(_("Banner added successfully"), "success")
            return redirect(url_for("banner.banner_list"))
        flash(*error)
        return render_template("banner/edit.html", form=form)
    # the page template does not render form.errors, so validation failures must be shown explicitly
    if request.method == "POST":
        flash_form_errors(form)
    return render_template("banner/edit.html", form=form)


@banner_bp.route("/add", methods=["POST"])
@admin_required
def banner_add():
    """Legacy POST-only add endpoint kept for compatibility (existing links and tests)."""
    form = BannerForm()
    if not form.validate_on_submit():
        flash_form_errors(form)
        return redirect(url_for("banner.banner_list"))
    banner, error = _banner_add_result(form)
    if banner is None:
        flash(*error)
    else:
        flash(_("Banner added successfully"), "success")
    return redirect(url_for("banner.banner_list"))


@banner_bp.route("/edit/<int:bid>", methods=["POST"])
@admin_required
def banner_edit(bid):
    form = BannerForm()
    if not form.validate_on_submit():
        flash_form_errors(form)
        return redirect(url_for("banner.banner_list"))

    banner = db.session.get(Banner, bid)
    if not banner:
        flash(_("Banner does not exist"), "warning")
        return redirect(url_for("banner.banner_list"))

    banner.link_url = safe_url(form.link_url.data or "")[: current_app.config.get("LINK_MAX_LEN", 500)]
    banner.title = (form.title.data or "").strip()[:100]
    banner.desc_text = (form.desc_text.data or "").strip()[:200]
    banner.sort = form.sort_num.data or 0
    banner.update_time = utc_now_str()

    img = form.banner_img.data
    old_path = banner.img_path
    new_path = None
    if img and img.filename:
        try:
            ext = img.filename.rsplit(".", 1)[1].lower()
        except (IndexError, AttributeError):
            flash(_("Filename is missing its extension"), "danger")
            return redirect(url_for("banner.banner_list"))
        final_name = build_safe_filename(
            img.filename,
            base_name_max_len=current_app.config.get("UPLOAD_BASE_NAME_LEN", 100),
        )
        save_dir = upload_dir("banner")
        save_path = os.path.join(save_dir, final_name)
        # the FileSize validator has read the stream; reset to the start so PIL can still recognize it
        img.stream.seek(0)
        try:
            process_and_save_image(
                img.stream,
                save_path,
                ext,
                max_width=current_app.config.get("BANNER_MAX_WIDTH", 1920),
                gif_max_frames=current_app.config.get("GIF_MAX_FRAMES", 200),
                gif_max_frame_height=current_app.config.get("GIF_MAX_FRAME_HEIGHT", 10000),
                gif_max_total_pixels=current_app.config.get("GIF_MAX_TOTAL_PIXELS", 120_000_000),
            )
        except ImageProcessError as e:
            flash(e.user_message, "danger")
            return redirect(url_for("banner.banner_list"))
        except Exception as e:
            log.error("Banner image processing failed: %s", e, exc_info=True)
            flash(_("Image processing failed, please try again"), "danger")
            return redirect(url_for("banner.banner_list"))
        new_path = f"/uploads/banner/{final_name}"
        banner.img_path = new_path

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        if new_path:
            remove_uploaded_file(new_path)
        log.error("Banner save failed bid=%s: %s", bid, e, exc_info=True)
        flash(_("Save failed; please try again"), "danger")
        return redirect(url_for("banner.banner_list"))
    if new_path and old_path and old_path != new_path and not remove_uploaded_file(old_path):
        log.info("old banner file does not exist or no deletion needed bid=%s path=%s", bid, old_path)
    flash(_("Changes saved"), "success")
    return redirect(url_for("banner.banner_list"))


@banner_bp.route("/del/<int:bid>", methods=["POST"])
@admin_required
def banner_del(bid):
    """Delete a banner record + its physical file (clean up the file only after the DB commit succeeds; compatible with the legacy /static/banner path from before the migration)"""
    banner = db.session.get(Banner, bid)
    if not banner:
        flash(_("Banner does not exist"), "warning")
        return redirect(url_for("banner.banner_list"))

    img_path = banner.img_path
    try:
        db.session.delete(banner)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        log.error("Banner delete failed bid=%s: %s", bid, e, exc_info=True)
        flash(_("Delete failed; please try again"), "danger")
        return redirect(url_for("banner.banner_list"))
    if img_path and not remove_uploaded_file(img_path):
        log.info("banner physical file does not exist or no deletion needed bid=%s path=%s", bid, img_path)
    flash(_("Deleted"), "success")
    return redirect(url_for("banner.banner_list"))


@banner_bp.route("/withdraw/<int:bid>", methods=["POST"])
@admin_required
def banner_withdraw(bid):
    """Withdraw (take down) a single carousel image: only mark it as not shown, keep the record and image, can be re-enabled."""
    banner = db.session.get(Banner, bid)
    if not banner:
        flash(_("Banner does not exist"), "warning")
        return redirect(url_for("banner.banner_list"))
    if not banner.is_active:
        flash(_("This banner is already withdrawn"), "info")
        return redirect(url_for("banner.banner_list"))

    banner.is_active = False
    banner.update_time = utc_now_str()  # withdrawal time
    db.session.commit()
    flash(_("Banner withdrawn, no longer shown on the homepage"), "success")
    return redirect(url_for("banner.banner_list"))


@banner_bp.route("/activate/<int:bid>", methods=["POST"])
@admin_required
def banner_activate(bid):
    """Re-enable a withdrawn carousel image, restoring it to the home page."""
    banner = db.session.get(Banner, bid)
    if not banner:
        flash(_("Banner does not exist"), "warning")
        return redirect(url_for("banner.banner_list"))
    if banner.is_active:
        flash(_("This banner is already active"), "info")
        return redirect(url_for("banner.banner_list"))

    banner.is_active = True
    banner.update_time = utc_now_str()  # enable time
    db.session.commit()
    flash(_("Banner re-enabled"), "success")
    return redirect(url_for("banner.banner_list"))
