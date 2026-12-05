"""管理员蓝图  --  登录,改密码,站点设置,图片上传.

登录态用 Flask-Login,表单用 Flask-WTF(含 CSRF);登录失败计数存储
(多 worker 共享),改密码后 logout 强制重新登录;图片上传走 Pillow
安全流程(解压炸弹防护 + 缩放).
"""

import contextlib
import hmac
import os
import re
import signal
import subprocess
import threading
import time
import zipfile
from functools import partial
from pathlib import Path

from flask import (
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_babel import _
from flask_login import current_user, login_required, login_user, logout_user
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from PIL import Image, UnidentifiedImageError
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import safe_join

from app.admin import admin_bp
from app.crypto import encrypt_secret
from app.database import (
    SCHEMA_VERSION,
    get_or_create_about_profile,
    get_or_create_site_setting,
    get_or_create_system_setting,
    init_db,
    pending_schema_migrations,
    run_schema_migrations,
    schema_version_cmp,
    sync_schema_version,
)
from app.extensions import (
    LOGIN_FAIL_LOCK_THRESHOLD,
    admin_required,
    check_login_lock,
    clear_login_fail,
    db,
    external_url_for,
    flash_form_errors,
    get_client_ip,
    log,
    rate_limit,
    record_login_fail,
    record_login_history,
    safe_redirect_path,
)
from app.forms import (
    AboutForm,
    ChangePwdForm,
    ForgotForm,
    LoginForm,
    ResetForm,
    SetupForm,
    SiteSettingForm,
    SystemSettingForm,
    UploadImageForm,
)
from app.mail import MailError, send_mail
from app.models import Admin, LoginHistory, SchemaVersion
from app.settings import DEFAULT_RUNTIME_VALUES, apply_runtime_settings
from app.timeutil import backup_stamp, from_epoch
from app.utils import (
    ImageProcessError,
    build_safe_filename,
    process_and_resize_logo,
    process_and_save_image,
    project_root,
    remove_uploaded_file,
    restore_isolated_marker_path,
    upload_dir,
)


@admin_bp.before_request
def _require_setup():
    """无管理员时,除引导页/静态资源外全部跳转到首次安装引导."""
    if request.endpoint in ("admin.setup", "admin.static"):
        return None
    try:
        count = db.session.scalar(db.select(db.func.count(Admin.id)))
    except Exception:
        try:
            from sqlalchemy import inspect as sa_inspect

            if sa_inspect(db.engine).has_table(Admin.__tablename__):
                return None
        except Exception:
            return None
        count = 0
    if not count:
        return redirect(url_for("admin.setup"))


@admin_bp.route("/login", methods=["GET", "POST"])
@rate_limit("login", limit=20, window_seconds=300)
def login():
    if current_user.is_authenticated:
        return redirect(url_for("admin.panel"))

    form = LoginForm()
    if form.validate_on_submit():
        ip = get_client_ip()
        username = form.username.data.strip()
        password = form.password.data

        locked, remain = check_login_lock(ip, username)
        if locked:
            record_login_history(username, ip, False)
            flash(_("登录失败次数过多,请 %(sec)s 秒后再试", sec=remain), "danger")
            return render_template("admin/login.html", form=form), 429

        admin = db.session.scalar(db.select(Admin).filter_by(username=username))
        if admin and check_password_hash(admin.password, password):
            login_user(admin, remember=False)
            session.permanent = True
            clear_login_fail(ip, username)
            record_login_history(username, ip, True)
            flash(_("登录成功"), "success")
            next_url = safe_redirect_path(request.args.get("next")) or url_for("admin.panel")
            return redirect(next_url)

        fails = record_login_fail(ip, username)
        record_login_history(username, ip, False)
        if fails >= LOGIN_FAIL_LOCK_THRESHOLD:
            flash(_("登录失败次数过多,请 5 分钟后再试"), "danger")
        else:
            flash(_("账号或密码错误（剩余尝试 %(n)s 次）", n=5 - fails), "danger")

    return render_template("admin/login.html", form=form)


@admin_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    session.clear()
    flash(_("已退出登录"), "info")
    return redirect(url_for("blog.index"))


@admin_bp.route("/panel", methods=["GET", "POST"])
@admin_required
def panel():
    """管理后台首页:左侧菜单 + 默认展示站点设置,便于后续扩展"""
    return _site_setting_view("admin/panel.html")


@admin_bp.route("/change_pwd", methods=["GET", "POST"])
@admin_required
def change_pwd():
    form = ChangePwdForm()
    if form.validate_on_submit():
        if not check_password_hash(current_user.password, form.old_pwd.data):
            flash(_("原密码错误"), "danger")
            return render_template("admin/change_pwd.html", form=form)
        current_user.password = generate_password_hash(form.new_pwd.data)
        # 版本号 +1:使改密前发出的找回链接失效(旧会话之外也要拦住这条旁路)
        current_user.token_version += 1
        db.session.commit()
        # 改密码后强制重新登录，使其他设备的会话失效
        logout_user()
        session.clear()
        flash(_("密码修改成功,请重新登录"), "success")
        return redirect(url_for("admin.login"))
    return render_template("admin/change_pwd.html", form=form)


@admin_bp.route("/site_setting", methods=["GET", "POST"])
@admin_required
def site_setting():
    return _site_setting_view("admin/site_setting.html")


@admin_bp.route("/about_setting", methods=["GET", "POST"])
@admin_required
def about_setting():
    """'关于我'编辑页:头像/邮箱/GitHub/个人主页/简介,数据存 about_profile 表"""
    about = get_or_create_about_profile()
    form = AboutForm()
    # 外链头像回填输入框，内部 URL 不回填
    if request.method == "GET" and about.about_avatar and about.about_avatar.startswith(("http://", "https://")):
        form.avatar_url.data = about.about_avatar
    if form.validate_on_submit():
        old_avatar = about.about_avatar
        # 头像:上传优先 > 外链 URL > 清除 > 保持不变
        avatar_file = form.avatar_upload.data
        if avatar_file and avatar_file.filename:
            avatar_file.stream.seek(0)
            try:
                ext = avatar_file.filename.rsplit(".", 1)[1].lower()
                final_name = build_safe_filename(
                    avatar_file.filename,
                    base_name_max_len=current_app.config.get("UPLOAD_BASE_NAME_LEN", 50),
                )
                save_path = os.path.join(upload_dir("image", "avatar"), final_name)
                process_and_resize_logo(avatar_file.stream, save_path, ext, max_edge=512)
                about.about_avatar = url_for("main.uploaded_file", category="image", filename=f"avatar/{final_name}")
            except Exception:
                log.error("头像上传失败", exc_info=True)
                flash(_("头像上传失败，请重试"), "danger")
                return render_template("admin/about_setting.html", form=form, about=about)
        elif form.avatar_url.data and form.avatar_url.data.strip():
            about.about_avatar = form.avatar_url.data.strip()
        elif form.avatar_clear.data:
            about.about_avatar = ""
        about.about_bio = (form.about_bio.data or "").strip()
        about.about_email = (form.about_email.data or "").strip().lower()
        about.about_github = (form.about_github.data or "").strip()
        about.about_homepage = (form.about_homepage.data or "").strip()
        about.about_nickname = (form.about_nickname.data or "").strip()
        db.session.commit()
        # 清理被替换的旧头像文件,避免磁盘堆积
        if old_avatar and old_avatar != about.about_avatar:
            remove_uploaded_file(old_avatar)
        flash(_("关于我信息保存完成"), "success")
        return redirect(url_for("admin.about_setting"))
    return render_template("admin/about_setting.html", form=form, about=about)


def _site_setting_view(template):
    """站点设置公共视图:panel 首页与独立站点设置页共用"""
    site = get_or_create_site_setting()
    form = SiteSettingForm(obj=site)
    if form.validate_on_submit():
        site.site_name = form.site_name.data.strip()
        # 记录旧背景/旧 Logo,换图成功后再清理磁盘
        old_bg_custom = site.bg_custom
        old_logo = site.logo_path
        # 背景:优先处理上传文件,其次自定义 URL,最后内置图库
        bg_style = form.bg_style.data or "bg1"
        if bg_style == "custom":
            upload = form.bg_upload.data
            if upload and upload.filename:
                upload.stream.seek(0)
                try:
                    ext = upload.filename.rsplit(".", 1)[1].lower()
                    final_name = build_safe_filename(
                        upload.filename,
                        base_name_max_len=current_app.config.get("UPLOAD_BASE_NAME_LEN", 50),
                    )
                    save_path = os.path.join(upload_dir("image", "backgrounds"), final_name)
                    process_and_save_image(upload.stream, save_path, ext, max_width=1920, quality=90)
                    site.bg_custom = url_for(
                        "main.uploaded_file", category="image", filename=f"backgrounds/{final_name}"
                    )
                    site.bg_style = "custom"
                except ImageProcessError as e:
                    flash(e.user_message, "danger")
                    return render_template(template, form=form, site=site)
                except Exception:
                    log.error("背景图上传失败", exc_info=True)
                    flash(_("背景图上传失败，请重试"), "danger")
                    return render_template(template, form=form, site=site)
            elif form.bg_custom.data and form.bg_custom.data.strip():
                site.bg_custom = form.bg_custom.data.strip()
                site.bg_style = "custom"
            else:
                # 选了 custom 但既没传图也没填 URL:回退内置背景,避免页面空白
                site.bg_custom = ""
                site.bg_style = "bg1"
        else:
            site.bg_custom = ""
            site.bg_style = bg_style
        # Logo:上传即保存,过大自动缩放(长边不超过配置上限)
        logo = form.logo_upload.data
        if logo and logo.filename:
            logo.stream.seek(0)
            try:
                ext = logo.filename.rsplit(".", 1)[1].lower()
                final_name = build_safe_filename(
                    logo.filename,
                    base_name_max_len=current_app.config.get("UPLOAD_BASE_NAME_LEN", 50),
                )
                save_path = os.path.join(upload_dir("image", "logo"), final_name)
                process_and_resize_logo(
                    logo.stream,
                    save_path,
                    ext,
                    max_edge=current_app.config.get("LOGO_MAX_EDGE", 400),
                )
                site.logo_path = url_for("main.uploaded_file", category="image", filename=f"logo/{final_name}")
            except Exception:
                log.error("Logo 上传失败", exc_info=True)
                flash(_("Logo 上传失败，请重试"), "danger")
                return render_template(template, form=form, site=site)
        # 评论总开关
        site.comments_enabled = bool(form.comments_enabled.data)
        site.rss_enabled = bool(form.rss_enabled.data)
        site.atom_enabled = bool(form.atom_enabled.data)
        # 栏目分类样式(书本树形 / 经典简洁)
        site.sidebar_style = form.sidebar_style.data if form.sidebar_style.data in ("book", "classic") else "book"
        db.session.commit()
        # 清理被替换的旧背景/旧 Logo 文件,避免磁盘堆积
        if old_bg_custom and old_bg_custom != site.bg_custom:
            remove_uploaded_file(old_bg_custom)
        if old_logo and old_logo != site.logo_path:
            remove_uploaded_file(old_logo)
        flash(_("站点设置保存完成"), "success")
        return redirect(url_for("admin.site_setting"))
    # panel 与独立设置页共用的表单模板未渲染 form.errors，校验失败时须显式提示
    if request.method == "POST":
        flash_form_errors(form)
    return render_template(template, form=form, site=site)


@admin_bp.route("/upload", methods=["POST"])
@admin_required
def upload_image():
    """接收编辑器上传的图片,自动压缩/缩放后返回 JSON {url} 或 {error}"""
    form = UploadImageForm()
    if not form.validate_on_submit():
        # 收集第一条错误
        for _, errs in form.errors.items():
            for err in errs:
                return jsonify({"error": err}), 400

    img = form.image.data
    try:
        ext = img.filename.rsplit(".", 1)[1].lower()
    except (IndexError, AttributeError):
        return jsonify({"error": _("文件名缺少扩展名")}), 400

    final_name = build_safe_filename(
        img.filename,
        base_name_max_len=current_app.config.get("UPLOAD_BASE_NAME_LEN", 100),
    )
    save_dir = upload_dir("image")
    save_path = os.path.join(save_dir, final_name)

    # FileSize 验证器读取过 stream,重置到开头避免 PIL 无法识别
    img.stream.seek(0)
    try:
        process_and_save_image(
            img.stream,
            save_path,
            ext,
            max_width=current_app.config.get("UPLOAD_MAX_WIDTH", 1200),
            gif_max_frames=current_app.config.get("GIF_MAX_FRAMES", 200),
            gif_max_frame_height=current_app.config.get("GIF_MAX_FRAME_HEIGHT", 10000),
            gif_max_total_pixels=current_app.config.get("GIF_MAX_TOTAL_PIXELS", 120_000_000),
        )
    except ImageProcessError as e:
        log.warning("GIF 上传被拒绝: %s", e)
        return jsonify({"error": e.user_message}), 400
    except Exception as e:
        # 图片本身非法(无法识别/损坏/超像素上限)属客户端错误,返回 400;
        # 其余(磁盘写失败等)才是服务端故障,返回 500
        if isinstance(e, (UnidentifiedImageError, ValueError, Image.DecompressionBombError)):
            log.warning("非法图片上传: %s", e)
            return jsonify({"error": _("无法识别的图片文件")}), 400
        log.error("图片处理失败: %s", e, exc_info=True)
        return jsonify({"error": _("图片处理失败,请重试")}), 500

    return jsonify({"url": f"/uploads/image/{final_name}"}), 200


_SETUP_LOCK_NAME = "microblog_setup"


def _setup_access_denied():
    """生产环境网页安装准入校验;通过返回 None,未带令牌跳转到带令牌 URL,其余返回 403 信息页."""
    if not current_app.config.get("IS_PRODUCTION"):
        return None
    expected = current_app.config.get("SETUP_TOKEN", "")
    if expected:
        provided = request.values.get("setup_token", "")
        if not provided:
            return redirect(url_for("admin.setup", setup_token=expected))
        # encode 后比较:compare_digest 对含非 ASCII 的 str 会抛 TypeError
        if hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
            return None
        message = _("安装链接无效：请在链接中携带初始化令牌（BLOG_SETUP_TOKEN）")
    else:
        message = _(
            "网页安装已在生产环境禁用：请通过 flask create-admin 创建管理员，"
            "或在环境变量配置 BLOG_SETUP_TOKEN 后以/admin/setup?setup_token=<值>访问"
        )
    return Response(f"<h1>403</h1><p>{message}</p>", 403, mimetype="text/html; charset=utf-8")


@admin_bp.route("/setup", methods=["GET", "POST"])
def setup():
    """首次安装引导：仅在 admin 表为空或缺失时可用，创建首个管理员账号；生产环境需初始化令牌。"""
    denied = _setup_access_denied()
    if denied is not None:
        return denied
    db.create_all()
    count = db.session.scalar(db.select(db.func.count(Admin.id))) or 0
    if count > 0:
        return redirect(url_for("admin.login"))
    form = SetupForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        if db.session.scalar(db.select(Admin).filter_by(username=username)):
            flash(_("该账号已存在"), "danger")
            return render_template("admin/setup.html", form=form)
        lock_conn = None
        try:
            if db.engine.dialect.name == "mysql":
                lock_conn = db.engine.connect()
                got = lock_conn.execute(db.text("SELECT GET_LOCK(:name, 10)"), {"name": _SETUP_LOCK_NAME}).scalar()
                if not got:
                    flash(_("已有安装流程进行中，请稍后再试"), "warning")
                    return render_template("admin/setup.html", form=form)
            else:
                # 占住 SQLite 写锁，使并发请求在本事务提交前阻塞并复查计数
                db.session.execute(db.text("UPDATE schema_version SET note = note"))
            if db.session.scalar(db.select(db.func.count(Admin.id))) or 0:
                db.session.rollback()
                flash(_("管理员已由其他进程创建,请直接登录"), "info")
                return redirect(url_for("admin.login"))
            admin = Admin(
                username=username,
                password=generate_password_hash(form.password.data),
                email=(form.email.data or "").strip().lower(),
            )
            db.session.add(admin)
            db.session.commit()
        except IntegrityError:
            # 并发下其他进程可能已抢先建号，复查确认后视为安装完成
            db.session.rollback()
            if db.session.scalar(db.select(db.func.count(Admin.id))):
                flash(_("管理员已由其他进程创建,请直接登录"), "info")
                return redirect(url_for("admin.login"))
            raise
        finally:
            if lock_conn is not None:
                with contextlib.suppress(Exception):
                    lock_conn.execute(db.text("SELECT RELEASE_LOCK(:name)"), {"name": _SETUP_LOCK_NAME})
                lock_conn.close()
        login_user(admin, remember=False)
        session.permanent = True
        flash(_("安装完成，欢迎使用"), "success")
        return redirect(url_for("admin.panel"))
    return render_template("admin/setup.html", form=form)


def _reset_serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="password-reset")


def _make_reset_token(admin):
    """签发重置令牌:payload 只带 uid 与令牌版本号。

    版本号(token_version)在每次改密码时 +1,校验时对不上即判为已失效,
    语义与原先的"密码哈希摘要"完全等价,但不再对任何口令类数据做哈希:
    URLSafeTimedSerializer 只签名不加密,摘要虽短仍是密文的派生值。
    """
    return _reset_serializer().dumps({"uid": admin.id, "tv": admin.token_version})


@admin_bp.route("/forgot", methods=["GET", "POST"])
@rate_limit("forgot", limit=5, window_seconds=300, fail_closed=True)
def forgot():
    if current_user.is_authenticated:
        return redirect(url_for("admin.panel"))
    form = ForgotForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        email = (form.email.data or "").strip().lower()
        admin = db.session.scalar(db.select(Admin).filter_by(username=username))
        if admin and admin.email and admin.email == email:
            try:
                token = _make_reset_token(admin)
                reset_url = external_url_for("admin.reset", token=token)
                send_mail(
                    admin.email,
                    _("重置密码"),
                    _("点击以下链接重置密码（30 分钟内有效）：\n\n%(url)s", url=reset_url),
                )
            except MailError as e:
                log.warning("找回密码邮件发送失败: %s", e)
        # 命中与否返回同一提示，防止账号枚举
        flash(_("若账号存在且已绑定邮箱，找回邮件已发送"), "info")
        return redirect(url_for("admin.login"))
    return render_template("admin/forgot.html", form=form)


@admin_bp.route("/reset/<token>", methods=["GET", "POST"])
def reset(token):
    if current_user.is_authenticated:
        return redirect(url_for("admin.panel"))
    try:
        data = _reset_serializer().loads(token, max_age=current_app.config.get("RESET_TOKEN_MAX_AGE", 1800))
    except (SignatureExpired, BadSignature):
        flash(_("重置链接无效或已过期"), "danger")
        return redirect(url_for("admin.forgot"))
    admin = db.session.get(Admin, data.get("uid"))
    tv = data.get("tv")
    if not admin or not isinstance(tv, int) or tv != admin.token_version:
        flash(_("重置链接无效或已过期"), "danger")
        return redirect(url_for("admin.forgot"))
    form = ResetForm()
    if form.validate_on_submit():
        res = db.session.execute(
            update(Admin)
            .where(Admin.id == admin.id, Admin.token_version == tv)
            .values(
                password=generate_password_hash(form.new_pwd.data),
                token_version=Admin.token_version + 1,
            )
        )
        if res.rowcount != 1:
            db.session.rollback()
            flash(_("重置链接无效或已过期"), "danger")
            return redirect(url_for("admin.forgot"))
        db.session.commit()
        flash(_("密码已重置，请用新密码登录"), "success")
        return redirect(url_for("admin.login"))
    return render_template("admin/reset.html", form=form)


@admin_bp.route("/system_setting", methods=["GET", "POST"])
@admin_required
def system_setting():
    """系统设置页：时区、运行时参数、SMTP 邮件与管理员邮箱。"""
    setting = get_or_create_system_setting()
    form = SystemSettingForm(obj=setting)
    if request.method == "GET":
        form.admin_email.data = current_user.email
        form.mail_password.data = ""
        if setting.auto_schema_migrate is None:
            form.auto_schema_migrate.data = bool(current_app.config.get("AUTO_SCHEMA_MIGRATE", True))
        if setting.allow_schema_ahead is None:
            form.allow_schema_ahead.data = bool(current_app.config.get("ALLOW_SCHEMA_AHEAD", False))
        if setting.cookie_secure is None:
            form.cookie_secure.data = bool(current_app.config.get("SESSION_COOKIE_SECURE", False))
    if form.validate_on_submit():
        setting.timezone = form.timezone.data.strip()
        setting.follow_browser_tz = bool(form.follow_browser_tz.data)
        setting.page_size = form.page_size.data
        setting.log_level = form.log_level.data or ""
        setting.log_format = form.log_format.data or ""
        setting.slow_request_ms = form.slow_request_ms.data
        setting.slow_query_ms = form.slow_query_ms.data
        setting.static_max_age = form.static_max_age.data
        setting.session_lifetime = form.session_lifetime.data
        setting.reset_token_max_age = form.reset_token_max_age.data
        setting.auto_schema_migrate = bool(form.auto_schema_migrate.data)
        setting.allow_schema_ahead = bool(form.allow_schema_ahead.data)
        setting.cookie_secure = bool(form.cookie_secure.data)
        setting.mail_host = (form.mail_host.data or "").strip()
        setting.mail_port = form.mail_port.data or 587
        setting.mail_user = (form.mail_user.data or "").strip()
        if form.mail_password.data:
            setting.mail_password = encrypt_secret(form.mail_password.data.strip())
        setting.mail_from = (form.mail_from.data or "").strip().lower()
        setting.mail_use_ssl = bool(form.mail_use_ssl.data)
        setting.mail_use_tls = bool(form.mail_use_tls.data)
        current_user.email = (form.admin_email.data or "").strip().lower()
        db.session.commit()
        apply_runtime_settings(current_app)
        flash(_("系统设置已保存"), "success")
        return redirect(url_for("admin.system_setting"))
    if request.method == "POST":
        flash_form_errors(form)
    return render_template(
        "admin/system_setting.html",
        form=form,
        setting=setting,
        defaults=DEFAULT_RUNTIME_VALUES,
    )


@admin_bp.route("/system_setting/defaults", methods=["POST"])
@admin_required
def system_setting_defaults():
    """把运行时参数写入推荐默认值并立即应用。"""
    setting = get_or_create_system_setting()
    for column, value in DEFAULT_RUNTIME_VALUES.items():
        setattr(setting, column, value)
    db.session.commit()
    apply_runtime_settings(current_app)
    flash(_("已应用默认设置"), "success")
    return redirect(url_for("admin.system_setting"))


def _login_history_view():
    """读取最近登录记录并渲染登录历史页。"""
    rows = (
        db.session.execute(
            db.select(LoginHistory).order_by(LoginHistory.create_time.desc(), LoginHistory.id.desc()).limit(50)
        )
        .scalars()
        .all()
    )
    records = [
        {
            "username": row.username,
            "ip": row.ip,
            "create_time": row.create_time,
            "success": bool(row.success),
        }
        for row in rows
    ]
    return render_template("admin/login_history.html", records=records)


@admin_bp.route("/login_history")
@admin_required
def login_history():
    """登录历史页。"""
    return _login_history_view()


@admin_bp.route("/account", methods=["GET", "POST"])
@admin_required
def account():
    """兼容旧链接：展示登录历史。"""
    return _login_history_view()


@admin_bp.route("/mail_setting", methods=["GET", "POST"])
@admin_required
def mail_setting():
    """兼容旧链接：跳转到系统设置页。"""
    return redirect(url_for("admin.system_setting"))


@admin_bp.route("/mail_test", methods=["POST"])
@admin_required
def mail_test():
    """发送测试邮件到当前管理员邮箱。"""
    to = (current_user.email or "").strip()
    if not to:
        flash(_("请先在「系统设置」页填写管理员邮箱"), "warning")
        return redirect(url_for("admin.system_setting"))
    try:
        send_mail(
            to,
            _("邮件配置测试"),
            _("这是一封测试邮件。若你收到此邮件，说明 SMTP 配置正确。"),
        )
        flash(_("测试邮件已发送，请查收（收件人：%(email)s）", email=to), "success")
    except MailError as e:
        log.warning("测试邮件发送失败: %s", e)
        flash(_("测试邮件发送失败，详情请查看应用日志"), "danger")
    return redirect(url_for("admin.system_setting"))


def _backup_dir():
    path = os.path.join(project_root(), "backups")
    os.makedirs(path, exist_ok=True)
    return path


def _db_type():
    return (os.environ.get("BLOG_DB_TYPE") or "sqlite").strip().lower()


def _sqlite_db_path():
    """当前 SQLite 库文件绝对路径；内存库等非文件型 SQLite 返回 None。"""
    url = db.engine.url
    if url.get_backend_name() != "sqlite":
        return None
    database = url.database
    if not database or database == ":memory:":
        return None
    return os.path.abspath(database)


def _mysql_creds():
    return {
        "host": os.environ.get("BLOG_MYSQL_HOST") or "localhost",
        "user": os.environ.get("BLOG_MYSQL_USER") or "root",
        "pwd": os.environ.get("BLOG_MYSQL_PWD") or "",
        "db": os.environ.get("BLOG_MYSQL_DB") or "microblog",
    }


# TLS 参数随客户端而异；默认要求校验服务端证书，显式配置本地例外才允许关闭
_TLS_VERIFY_CANDIDATES = (("--ssl-mode=VERIFY_IDENTITY",), ("--ssl-mode=VERIFY_CA",))
_TLS_DISABLE_CANDIDATES = (("--skip-ssl",), ("--ssl-mode=DISABLED",), ())


def _mysql_tls_args():
    """按配置生成 mysql/mysqldump 的 TLS 参数；证书校验失败不自动降级。"""
    mode = os.environ.get("BLOG_MYSQL_TLS_MODE", "verify-identity").strip().lower()
    if mode in ("disabled", "none", "off"):
        if os.environ.get("BLOG_MYSQL_TLS_ALLOW_DISABLED", "").strip().lower() not in ("1", "true", "yes", "on"):
            raise RuntimeError("已禁止 MySQL 禁用 TLS；如仅在可信网络使用，请设置 BLOG_MYSQL_TLS_ALLOW_DISABLED=true")
        return _TLS_DISABLE_CANDIDATES
    if mode in ("verify-identity", "verify-ca"):
        ordered = _TLS_VERIFY_CANDIDATES
        if mode == "verify-ca":
            ordered = tuple(reversed(ordered))
        ca = os.environ.get("BLOG_MYSQL_SSL_CA", "").strip()
        return tuple((*tls, "--ssl-ca", ca) if ca else tls for tls in ordered)
    if mode in ("preferred", "required"):
        return (("--ssl-mode=PREFERRED",), ("--ssl-mode=REQUIRED",), ())
    raise RuntimeError(f"不支持的 BLOG_MYSQL_TLS_MODE: {mode}")


# mysqldump 兼容参数候选，逐级退回默认行为：
#   --no-tablespaces：业务账号无 PROCESS 权限时 dump 表空间语句报错
#   --set-gtid-purged=OFF：恢复端无 SUPER 权限时 GTID 语句会失败
_MYSQLDUMP_EXTRA_CANDIDATES = (
    ("--no-tablespaces", "--set-gtid-purged=OFF"),
    ("--set-gtid-purged=OFF",),
    (),
)

# 上一次跑通的参数组合，按客户端可执行文件缓存
_client_args_cache: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {}

# 客户端无法识别参数的报错特征
_UNKNOWN_OPTION_MARKERS = ("unknown option", "unknown variable", "unrecognized option")


def _is_unknown_option_error(stderr):
    """客户端是否因'不认识该参数'而失败(如 MySQL 8.4: unknown option '--skip-ssl')"""
    low = stderr.lower()
    return any(marker in low for marker in _UNKNOWN_OPTION_MARKERS)


def _arg_identity(arg):
    """参数名归一化(去引导线,去 =值,小写),用于把报错参数匹配回候选组合."""
    if "=" in arg:
        return arg.split("=", 1)[0].lstrip("-").lower()
    return arg.lstrip("-").lower()


def _unknown_option_name(stderr):
    """从客户端报错中提取'不认识'的参数名;解析不出返回 None.

    形态示例:`unknown option '--no-tablespaces'` / `unknown variable 'set-gtid-purged'`.
    """
    m = re.search(r"unknown (?:option|variable)\s+['\"]?(-?-?[A-Za-z0-9_=-]+)", stderr)
    if not m:
        return None
    arg = m.group(1)
    return arg.split("=", 1)[0].lstrip("-").lower() if "=" in arg else _arg_identity(arg)


def _run_db_client(build_cmd, binary, env, extra_candidates=((),), **kwargs):
    """执行 mysql / mysqldump 子进程，返回 CompletedProcess；失败抛携带 stderr 的 RuntimeError。

    build_cmd(tls_args, extra_args) -> list[str]，由候选参数拼出完整命令行。
    按 tls × extra 候选顺序试错；报 unknown option 时跳过含该参数的组合，其余错误原样透出。
    跑通后缓存参数组合，后续调用免试错。未知选项在参数解析阶段即失败，重试无副作用。
    """
    if binary in _client_args_cache:
        combos = [_client_args_cache[binary]]
    else:
        combos = [(tls, extra) for tls in _mysql_tls_args() for extra in extra_candidates]
    i = 0
    while i < len(combos):
        tls_args, extra_args = combos[i]
        cmd = build_cmd(tls_args, extra_args)
        try:
            result = subprocess.run(cmd, capture_output=True, env=env, **kwargs)
        except FileNotFoundError:
            raise RuntimeError(f"未找到 {binary} 客户端，请先安装 MySQL/MariaDB 客户端（容器镜像已内置）") from None
        if result.returncode == 0:
            _client_args_cache[binary] = (tls_args, extra_args)
            return result
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        if _is_unknown_option_error(stderr):
            bad = _unknown_option_name(stderr)
            j = i + 1
            if bad:
                # 形如 --ssl-mode=X 的参数：只有取值相同才跳过，其他取值仍可尝试
                bad_args = {_arg_identity(a): a for a in (*combos[i][0], *combos[i][1])}
                skip_arg = bad_args.get(bad)
                while j < len(combos) and skip_arg in (*combos[j][0], *combos[j][1]):
                    j += 1
            log.warning("%s 客户端不支持 %s，换下一个候选参数重试", binary, bad or "该参数")
            i = j
            continue
        raise RuntimeError(stderr or f"{binary} exited with code {result.returncode}")
    raise RuntimeError(f"未找到 {binary} 可用的参数组合，请检查客户端版本")


def _safe_backup_name(name):
    """仅允许 backup_* / mysql_backup_* / sqlite_backup_* 的纯文件名，防路径穿越。"""
    if not name or name != os.path.basename(name) or name.startswith("."):
        return False
    return name.startswith(("backup_", "mysql_backup_", "sqlite_backup_")) and name.endswith((".zip", ".db", ".sql"))


def _resolved_backup_path(name):
    """把备份文件名解析为 backups 目录内的绝对路径；非法名称返回 None。"""
    if not _safe_backup_name(name):
        return None
    return safe_join(_backup_dir(), name)


def _list_backups(backup_dir):
    files = []
    for name in os.listdir(backup_dir):
        if not _safe_backup_name(name):
            continue
        p = os.path.join(backup_dir, name)
        if os.path.isfile(p):
            st = os.stat(p)
            files.append(
                {
                    "name": name,
                    "size": st.st_size,
                    "mtime_str": from_epoch(st.st_mtime),
                }
            )
    files.sort(key=lambda x: x["name"], reverse=True)
    return files


def _mysqldump_cmd(creds, tls_args, extra_args=()):
    """拼 mysqldump 命令行;tls_args/extra_args 由 _run_db_client 试错决定.

    固定参数:
    --single-transaction:InnoDB 一致性快照,备份不阻塞业务;同时避免默认
      --lock-tables 对非 root 账号(无 LOCK TABLES 权限)的依赖
    --skip-add-locks:dump 内不生成 LOCK TABLES,恢复端不会因元数据锁(MDL)等待挂起
    --default-character-set=utf8mb4:避免中文数据乱码
    extra_args 候选(非 root 兼容,见 _MYSQLDUMP_EXTRA_CANDIDATES):
      --no-tablespaces / --set-gtid-purged=OFF
    注:mysqldump 不支持 --connect-timeout(exit 7 unknown variable),
    连接失败由子进程 timeout=120 上限保护;口令走 MYSQL_PWD 环境变量,不进命令行
    """
    return [
        "mysqldump",
        "--single-transaction",
        "--skip-add-locks",
        "--default-character-set=utf8mb4",
        *tls_args,
        *extra_args,
        "-h",
        creds["host"],
        "-u",
        creds["user"],
        creds["db"],
    ]


def _mysql_restore_cmd(creds, tls_args, extra_args=()):
    """拼 mysql 恢复命令行(dump 内容从 stdin 喂入);tls_args 语义同 _mysqldump_cmd."""
    return [
        "mysql",
        "--default-character-set=utf8mb4",
        "--connect-timeout=10",
        *tls_args,
        "-h",
        creds["host"],
        "-u",
        creds["user"],
        creds["db"],
    ]


def _strip_lock_statements(data: bytes) -> bytes:
    """过滤 dump 中的 LOCK/UNLOCK TABLES 行,避免恢复期间被元数据锁阻塞."""
    return b"\n".join(
        line for line in data.split(b"\n") if not line.lstrip().startswith((b"LOCK TABLES", b"UNLOCK TABLES"))
    )


def _rollback_mysql_restore(snapshot_name: str) -> bool:
    """恢复失败后用恢复前快照重导一次;返回回滚是否成功."""
    try:
        data, kind = _backup_payload(os.path.join(_backup_dir(), snapshot_name))
        if kind != "sql":
            log.error("恢复回滚快照类型异常: %s", kind)
            return False
        c = _mysql_creds()
        env = os.environ.copy()
        env["MYSQL_PWD"] = c["pwd"]
        db.session.remove()
        db.engine.dispose()
        _run_db_client(partial(_mysql_restore_cmd, c), "mysql", env, input=_strip_lock_statements(data), timeout=120)
        db.engine.dispose()
        with db.engine.connect() as conn:
            return bool(conn.execute(db.text("SELECT COUNT(*) FROM admin")).scalar())
    except Exception as e:
        log.error("恢复回滚失败: %s", e, exc_info=True)
        return False


def _flash_restore_failure():
    """按数据库类型与回滚结果给出恢复失败提示."""
    if current_app.config.get("RESTORE_ISOLATED"):
        flash(_("恢复失败且回滚未完成，站点已进入恢复隔离状态，请处理后重新执行恢复"), "danger")
    elif _db_type() == "mysql":
        flash(_("恢复失败，数据库已回滚到恢复前状态，详情请查看应用日志"), "danger")
    else:
        flash(_("恢复失败，详情请查看应用日志"), "danger")


def mark_restore_isolated():
    """进入恢复隔离:置位配置并落盘标记,保证跨进程重启仍然生效."""
    current_app.config["RESTORE_ISOLATED"] = True
    log.error("恢复失败且回滚未完成,站点进入恢复隔离状态")
    marker = restore_isolated_marker_path()
    try:
        os.makedirs(os.path.dirname(marker), exist_ok=True)
        with open(marker, "w", encoding="utf-8") as f:
            f.write(backup_stamp())
    except OSError:
        log.error("恢复隔离标记文件写入失败,进程重启后隔离状态将丢失", exc_info=True)


def clear_restore_isolated():
    """解除恢复隔离:清除配置与标记文件."""
    current_app.config["RESTORE_ISOLATED"] = False
    try:
        os.remove(restore_isolated_marker_path())
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("恢复隔离标记文件删除失败", exc_info=True)


def _create_backup(backup_dir, tag=""):
    """备份打包为 zip:内含 .db(SQLite)或 .sql(MySQL)单个文件.

    SQLite 使用 VACUUM INTO 生成一致性快照(而非直接拷贝活动文件,避免
    并发写入导致备份文件损坏);MySQL 走 mysqldump.

    tag: 文件名标记.恢复前自动备份传 "_snapshot",与手动备份在列表中直观区分.
    """
    # 文件名精确到毫秒并带数据库类型前缀，用于区分备份来源
    timestamp = backup_stamp()
    db_prefix = "mysql" if _db_type() == "mysql" else "sqlite"
    zip_name = f"{db_prefix}_backup_{timestamp}{tag}.zip"
    zip_path = os.path.join(backup_dir, zip_name)
    if _db_type() == "mysql":
        c = _mysql_creds()
        env = os.environ.copy()
        env["MYSQL_PWD"] = c["pwd"]
        inner_name = f"{db_prefix}_backup_{timestamp}.sql"
        result = _run_db_client(
            partial(_mysqldump_cmd, c),
            "mysqldump",
            env,
            extra_candidates=_MYSQLDUMP_EXTRA_CANDIDATES,
            timeout=120,
        )
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(inner_name, result.stdout)
        return zip_name
    # SQLite:用 VACUUM INTO 生成一致性快照,避免热拷贝损坏
    inner_name = f"{db_prefix}_backup_{timestamp}.db"
    snapshot_path = os.path.join(backup_dir, f".snapshot_{timestamp}.db")
    try:
        with db.engine.begin() as conn:
            conn.execute(db.text("VACUUM INTO :path"), {"path": snapshot_path})
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(snapshot_path, arcname=inner_name)
    finally:
        # 清理临时快照文件
        try:
            if os.path.exists(snapshot_path):
                os.remove(snapshot_path)
        except OSError:
            pass
    return zip_name


def _backup_payload(path):
    """读取备份内容为 (bytes, kind),kind ∈ {"db", "sql"}.兼容 .zip 与旧版 .db/.sql.

    path 必须为 _resolved_backup_path() 解析出的安全绝对路径.
    """
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            for n in zf.namelist():
                if n.endswith(".db"):
                    return zf.read(n), "db"
                if n.endswith(".sql"):
                    return zf.read(n), "sql"
        raise ValueError("zip 内未找到数据库文件")
    if path.endswith(".db"):
        with open(path, "rb") as f:
            return f.read(), "db"
    with open(path, "rb") as f:
        return f.read(), "sql"


@admin_bp.route("/backup", methods=["GET", "POST"])
@admin_required
def backup():
    backup_dir = _backup_dir()
    if request.method == "POST":
        try:
            filename = _create_backup(backup_dir)
            flash(_("备份成功：%(name)s", name=filename), "success")
        except Exception as e:
            # 原始错误含 mysqldump stderr（DB 主机 / 库名 / 账号），不上页面
            log.error("备份失败: %s", e, exc_info=True)
            flash(_("备份失败，详情请查看应用日志"), "danger")
        return redirect(url_for("admin.backup"))
    return render_template("admin/backup.html", backups=_list_backups(backup_dir), db_type=_db_type())


@admin_bp.route("/backup/download/<name>")
@admin_required
def backup_download(name):
    if not _safe_backup_name(name):
        abort(404)
    return send_from_directory(_backup_dir(), name, as_attachment=True)


@admin_bp.route("/backup/delete/<name>", methods=["POST"])
@admin_required
def backup_delete(name):
    path = _resolved_backup_path(name)
    if not path:
        abort(404)
    try:
        os.remove(path)
        flash(_("备份已删除"), "success")
    except OSError:
        flash(_("删除失败"), "danger")
    return redirect(url_for("admin.backup"))


@admin_bp.route("/migrate", methods=["GET", "POST"])
@admin_required
def migrate_db():
    """数据库 schema 迁移页：展示当前 / 目标版本与待应用迁移，支持手动触发。"""
    if request.method == "POST":
        try:
            light_failures = init_db()
            applied = run_schema_migrations()
        except Exception as e:
            log.error("数据库迁移失败: %s", e, exc_info=True)
            flash(_("数据库迁移失败，详情请查看应用日志"), "danger")
            return redirect(url_for("admin.migrate_db"))
        if light_failures:
            current_app.config["LIGHT_MIGRATE_FAILED"] = True
            current_app.config["SCHEMA_UPGRADE_PENDING"] = True
            flash(_("迁移未全部成功（%(steps)s），详情请查看应用日志", steps="、".join(light_failures)), "danger")
            return redirect(url_for("admin.migrate_db"))
        current_app.config["LIGHT_MIGRATE_FAILED"] = False
        if applied:
            names = "、".join(f"v{v}（{desc}）" for v, desc in applied)
            flash(_("迁移完成：%(names)s", names=names), "success")
        else:
            flash(_("数据库已是最新 schema 版本，无需迁移"), "info")
        current_app.config["SCHEMA_UPGRADE_PENDING"] = False
        return redirect(url_for("admin.migrate_db"))

    current = sync_schema_version()
    pending = pending_schema_migrations(current)
    if current_app.config.get("LIGHT_MIGRATE_FAILED"):
        flash(_("数据库结构检查未全部完成，站点处于维护状态；点击下方按钮重试迁移"), "danger")
    ahead = current is not None and schema_version_cmp(current, SCHEMA_VERSION) > 0
    ver_cmp = 1 if current is None else schema_version_cmp(current, SCHEMA_VERSION)
    up_to_date = not pending and not ahead and ver_cmp == 0
    migration_missing = not pending and not ahead and ver_cmp < 0
    history = (
        db.session.execute(
            db.select(SchemaVersion).order_by(SchemaVersion.applied_time.desc(), SchemaVersion.version.desc())
        )
        .scalars()
        .all()
    )
    return render_template(
        "admin/migrate_db.html",
        current_version=current,
        target_version=SCHEMA_VERSION,
        pending=pending,
        up_to_date=up_to_date,
        migration_missing=migration_missing,
        ahead=ahead,
        history=history[:20],
        auto_migrate=current_app.config.get("AUTO_SCHEMA_MIGRATE", True),
    )


# 恢复互斥：进程内锁覆盖单 worker，跨进程锁覆盖多 worker 并发恢复
_restore_lock = threading.Lock()
# 锁文件超过该秒数视为残留
_RESTORE_LOCK_STALE_SECONDS = 3600
# 本进程持有的锁文件句柄:(fd, path);未持有时为 None
_restore_lock_file = None


def _acquire_restore_file_lock() -> bool:
    """获取跨进程恢复锁(backups/.restore.lock,O_CREAT|O_EXCL 独占创建).

    返回 False 表示已有恢复在进行.目录不可写等异常下退化为'放行':
    进程内锁仍然生效,且宁可允许恢复也不能把功能彻底锁死.
    """
    global _restore_lock_file
    path = os.path.join(_backup_dir(), ".restore.lock")
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            stale = time.time() - os.path.getmtime(path) > _RESTORE_LOCK_STALE_SECONDS
            if not stale:
                return False
            log.warning("发现残留恢复锁（超过 %ss），接管: %s", _RESTORE_LOCK_STALE_SECONDS, path)
            os.remove(path)
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return False
    except OSError as e:
        log.warning("创建恢复锁文件失败，退化为进程内锁: %s", e)
        _restore_lock_file = None
        return True
    with contextlib.suppress(OSError):
        os.write(fd, str(os.getpid()).encode("ascii"))
    _restore_lock_file = (fd, path)
    return True


def _release_restore_file_lock():
    """释放跨进程恢复锁(关闭句柄并删除锁文件)"""
    global _restore_lock_file
    if not _restore_lock_file:
        return
    fd, path = _restore_lock_file
    _restore_lock_file = None
    with contextlib.suppress(OSError):
        os.close(fd)
    with contextlib.suppress(OSError):
        os.remove(path)


def _request_worker_recycle() -> bool:
    """请求 gunicorn 平滑重启(SIGHUP 给 master),让所有 worker 重新打开数据库.

    恢复等于'换库文件 / 重建所有表',但恢复请求只能归还自己 worker 的连接
    (db.session.remove + engine.dispose):其它 worker 仍持有指向旧库的连接,
    会继续返回恢复前的数据,甚至把旧内容再写回去.
    gunicorn master 收到 SIGHUP 会平滑重启全部 worker(在途请求先处理完),
    新 worker 重新建连即可看到恢复后的数据;waitress/开发服务器是单进程,
    父进程不是 gunicorn 时不做任何事.
    """
    if os.name != "posix":
        return False
    try:
        with open(f"/proc/{os.getppid()}/cmdline", "rb") as f:
            cmdline = f.read().decode("utf-8", "replace")
    except OSError:
        return False
    if "gunicorn" not in cmdline:
        return False
    sighup = getattr(signal, "SIGHUP", None)  # Windows 无 SIGHUP;posix 守卫已拦截,此处为类型检查与双保险
    if sighup is None:
        return False
    try:
        os.kill(os.getppid(), sighup)
    except OSError as e:
        log.warning("向 gunicorn 发送 SIGHUP 失败，请手动重启服务: %s", e)
        return False
    log.info("已请求 gunicorn 平滑重启，确保所有 worker 重新打开恢复后的数据库")
    return True


_REQUIRED_BACKUP_TABLES = frozenset(
    {
        "admin",
        "article",
        "banner",
        "category",
        "comment",
        "login_attempt",
        "login_history",
        "rate_limit",
        "rate_limit_counter",
        "reply",
        "schema_version",
        "site_setting",
        "system_settings",
        "vote_log",
    }
)


def _missing_backup_tables(tables) -> list[str]:
    """返回备份中缺失的核心表名。"""
    return sorted(_REQUIRED_BACKUP_TABLES - set(tables))


def _verify_sqlite_backup_file(path: str):
    """校验待恢复的 SQLite 备份文件:结构完好 + 核心表齐全 + admin 有数据.

    在'替换线上库之前'对临时文件校验:损坏或空白的备份不允许覆盖线上库,
    否则会出现'提示恢复成功,但从此无法登录后台,只能靠快照回滚'的最坏结果.
    使用独立引擎(不复用应用连接池),校验过程完全不碰线上库.
    """
    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{Path(path).as_posix()}")
    try:
        try:
            with engine.connect() as conn:
                status = conn.execute(db.text("PRAGMA integrity_check")).scalar()
                if str(status).strip().lower() != "ok":
                    raise RuntimeError(
                        _("恢复失败：备份文件已损坏（SQLite integrity_check: %(status)s）", status=status)
                    )
                tables = {row[0] for row in conn.execute(db.text("SELECT name FROM sqlite_master WHERE type='table'"))}
                missing = _missing_backup_tables(tables)
                if missing:
                    raise RuntimeError(
                        _("恢复不完整：备份中缺少核心业务表（%(tables)s），请确认该文件是本博客的完整数据库备份")
                        % {"tables": ", ".join(missing)},
                    )
                admin_count = conn.execute(db.text("SELECT COUNT(*) FROM admin")).scalar()
            if not admin_count:
                raise RuntimeError(_("恢复不完整：admin 表为空，恢复后无法登录后台，请重新执行恢复"))
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(_("恢复失败：备份文件不是有效的 SQLite 数据库（%(err)s）", err=e)) from e
    finally:
        engine.dispose()


def _restore_sqlite_database(data: bytes) -> bool:
    """用备份内容替换当前 SQLite 库文件;返回是否需要人工重启服务.

    步骤:写临时文件 -> 校验该临时文件 -> os.replace 原子替换 -> 请求 worker 回收.
    - 原子替换:其它 worker 若正在读旧库,看到的仍是替换前完整的旧 inode
      (数据稍旧但一致),不会读到写了一半的文件  --  旧实现以 "wb" 直接覆盖
      活动库文件,多 worker 下极易产生 "database disk image is malformed".
    - 先校验后替换:损坏/空白的备份不会碰到线上库.
    - 仅 Windows 上库文件被独占打开,无法原子替换时才退化为就地覆盖,此时如又
      无法触发 worker 回收,就必须提示人工重启(返回 True).
    """
    path = _sqlite_db_path()
    if not path:
        raise RuntimeError(
            _(
                "当前数据库不是文件型 SQLite（如内存库），无法从备份恢复；"
                "请改用 MySQL，或设置 BLOG_SQLITE_PATH 指向库文件后重试"
            )
        )
    # 归还连接并清空连接池，否则 Windows 上文件被占用无法替换
    db.session.remove()
    db.engine.dispose()
    tmp_path = f"{path}.restore-{os.getpid()}.tmp"
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        _verify_sqlite_backup_file(tmp_path)
        atomic = True
        try:
            os.replace(tmp_path, path)
        except OSError as e:
            atomic = False
            log.warning("原子替换 SQLite 库失败（%s），退化为就地覆盖: %s", e, path)
            with open(path, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
    # 丢弃恢复前的连接缓存，让后续请求读到新文件
    db.engine.dispose()
    recycled = _request_worker_recycle()
    if not atomic:
        log.warning("SQLite 恢复使用了非原子覆盖，如站点异常请重启服务")
    return (not atomic) and not recycled


@admin_bp.route("/backup/restore/<name>", methods=["POST"])
@admin_required
def backup_restore(name):
    path = _resolved_backup_path(name)
    if not path:
        abort(404)
    if not os.path.isfile(path):
        flash(_("备份文件不存在"), "danger")
        return redirect(url_for("admin.backup"))
    if not _restore_lock.acquire(blocking=False):
        flash(_("已有恢复任务进行中，请勿重复提交"), "warning")
        return redirect(url_for("admin.backup"))
    try:
        if not _acquire_restore_file_lock():
            flash(_("已有恢复任务进行中（可能来自其他进程或标签页），请稍后重试"), "warning")
            return redirect(url_for("admin.backup"))
        data, _kind = _backup_payload(path)
        # 按 zip 内实际内容校验备份类型，防止跨数据库类型误恢复
        if _db_type() == "mysql" and _kind != "sql":
            flash(
                _("恢复失败：该备份为 SQLite（.db）格式，无法恢复到 MySQL 数据库；如需迁移数据请手动处理"),
                "danger",
            )
            return redirect(url_for("admin.backup"))
        if _db_type() == "sqlite" and _kind != "db":
            flash(
                _("恢复失败：该备份为 MySQL（.sql）格式，无法恢复到 SQLite 数据库；如需迁移数据请手动处理"),
                "danger",
            )
            return redirect(url_for("admin.backup"))
        if _db_type() == "mysql":
            data = _strip_lock_statements(data)
        # 恢复前自动备份一次（文件名带 _snapshot 标记），便于回滚
        try:
            snapshot_name = _create_backup(_backup_dir(), tag="_snapshot")
        except Exception as e:
            # 快照失败意味着尚未开始恢复,不能沿用"已回滚"提示误导排查
            log.error("恢复前快照创建失败,已中止恢复: %s", e, exc_info=True)
            flash(_("恢复前快照创建失败，已中止本次恢复，数据库未做任何改动，详情请查看应用日志"), "danger")
            return redirect(url_for("admin.backup"))
        # SQLite 分支据其返回值判断是否需要提示人工重启(见 _restore_sqlite_database)
        restart_needed = False
        if _db_type() == "mysql":
            c = _mysql_creds()
            env = os.environ.copy()
            env["MYSQL_PWD"] = c["pwd"]
            try:
                # 归还当前请求的连接并清空连接池，避免元数据锁阻塞恢复端的 DROP TABLE
                db.session.remove()
                db.engine.dispose()
                _run_db_client(partial(_mysql_restore_cmd, c), "mysql", env, input=data, timeout=120)
                db.engine.dispose()
                with db.engine.connect() as conn:
                    tables = {
                        row[0]
                        for row in conn.execute(
                            db.text(
                                "SELECT table_name FROM information_schema.tables "
                                "WHERE table_schema = :db AND table_type = 'BASE TABLE'"
                            ),
                            {"db": c["db"]},
                        )
                    }
                    missing = _missing_backup_tables(tables)
                    admin_count = 0
                    if not missing:
                        admin_count = conn.execute(db.text("SELECT COUNT(*) FROM admin")).scalar()
                if missing:
                    raise RuntimeError(
                        _("恢复不完整：备份中缺少核心业务表（%(tables)s），请重新执行恢复或使用完整备份")
                        % {"tables": ", ".join(missing)},
                    )
                if not admin_count:
                    raise RuntimeError(_("恢复不完整：admin 表缺失或无数据，请直接重新执行一次恢复"))
                # 请求 gunicorn 平滑重启，让其它 worker 重建连接
                _request_worker_recycle()
            except Exception:
                if _rollback_mysql_restore(snapshot_name):
                    log.info("恢复失败,已用恢复前快照回滚")
                    raise
                mark_restore_isolated()
                raise
        else:
            restart_needed = _restore_sqlite_database(data)
        clear_restore_isolated()
        flash(_("恢复成功"), "success")
        if restart_needed:
            flash(
                _(
                    "提示：本次恢复无法自动重载（未使用原子替换且未能触发服务平滑重启），"
                    "请重启一次服务（gunicorn/容器）后再使用，否则其它进程可能仍读到旧数据"
                ),
                "warning",
            )
    except subprocess.TimeoutExpired:
        log.error("MySQL 恢复超时", exc_info=True)
        _flash_restore_failure()
    except Exception as e:
        # 异常后 Session 处于待回滚态，先 rollback 再降级
        db.session.rollback()
        log.error("恢复失败: %s", e, exc_info=True)
        _flash_restore_failure()
    finally:
        _release_restore_file_lock()
        _restore_lock.release()
    return redirect(url_for("admin.backup"))
