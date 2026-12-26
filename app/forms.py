"""Flask-WTF form classes."""

from flask_babel import lazy_gettext as _l
from flask_wtf import FlaskForm
from flask_wtf.file import FileAllowed, FileField, FileSize
from wtforms import (
    BooleanField,
    IntegerField,
    PasswordField,
    SelectField,
    StringField,
    SubmitField,
    TextAreaField,
)
from wtforms.validators import (
    DataRequired,
    Email,
    Length,
    NumberRange,
    Optional,
    ValidationError,
)

from app.timeutil import is_valid_timezone


class LoginForm(FlaskForm):
    username = StringField("Username", validators=[DataRequired(), Length(max=50)])
    password = PasswordField("Password", validators=[DataRequired()])
    submit = SubmitField("Login")


class ChangePwdForm(FlaskForm):
    old_pwd = PasswordField("Current password", validators=[DataRequired()])
    new_pwd = PasswordField("New password", validators=[DataRequired(), Length(min=6, max=128)])
    confirm_pwd = PasswordField("Confirm new password", validators=[DataRequired()])

    def validate_confirm_pwd(self, field):
        if field.data != self.new_pwd.data:
            raise ValidationError("The two new passwords do not match")


class SetupForm(FlaskForm):
    """First-install wizard: create the admin account + email + password"""

    username = StringField("Username", validators=[DataRequired(), Length(max=50)])
    email = StringField("Email", validators=[Optional(), Email(), Length(max=200)])
    password = PasswordField("Password", validators=[DataRequired(), Length(min=6, max=128)])
    confirm_password = PasswordField("Confirm password", validators=[DataRequired()])
    submit = SubmitField("Complete installation")

    def validate_confirm_password(self, field):
        if field.data != self.password.data:
            raise ValidationError("The two passwords do not match")


class ForgotForm(FlaskForm):
    username = StringField("Username", validators=[DataRequired(), Length(max=50)])
    email = StringField("Email", validators=[DataRequired(), Email(), Length(max=200)])
    submit = SubmitField("Send reset email")


class ResetForm(FlaskForm):
    new_pwd = PasswordField("New password", validators=[DataRequired(), Length(min=6, max=128)])
    confirm_pwd = PasswordField("Confirm new password", validators=[DataRequired()])
    submit = SubmitField("Reset password")

    def validate_confirm_pwd(self, field):
        if field.data != self.new_pwd.data:
            raise ValidationError("The two new passwords do not match")


LOG_LEVEL_CHOICES = [
    ("", _l("Follow environment variable")),
    ("AUTO", _l("Auto")),
    ("DEBUG", "DEBUG"),
    ("INFO", "INFO"),
    ("WARNING", "WARNING"),
    ("ERROR", "ERROR"),
    ("CRITICAL", "CRITICAL"),
]

LOG_FORMAT_CHOICES = [
    ("", _l("Follow environment variable")),
    ("auto", _l("Auto")),
    ("json", "JSON"),
    ("text", _l("Text")),
]


class SystemSettingForm(FlaskForm):
    """System settings: timezone, runtime parameters, and SMTP mail config."""

    timezone = StringField("Site timezone", validators=[DataRequired(), Length(max=100)])
    follow_browser_tz = BooleanField("Follow visitor browser timezone")
    page_size = IntegerField("Items per page", validators=[Optional(), NumberRange(min=1, max=100)])
    log_level = SelectField("Log level", choices=LOG_LEVEL_CHOICES, validators=[Optional()])
    log_format = SelectField("Log format", choices=LOG_FORMAT_CHOICES, validators=[Optional()])
    slow_request_ms = IntegerField("Slow-request threshold (ms)", validators=[Optional(), NumberRange(min=0)])
    slow_query_ms = IntegerField("Slow-SQL threshold (ms)", validators=[Optional(), NumberRange(min=0)])
    static_max_age = IntegerField("Static-asset cache seconds", validators=[Optional(), NumberRange(min=0)])
    session_lifetime = IntegerField("Session lifetime (seconds)", validators=[Optional(), NumberRange(min=1)])
    reset_token_max_age = IntegerField("Reset-token lifetime (seconds)", validators=[Optional(), NumberRange(min=1)])
    auto_schema_migrate = BooleanField("Automatically migrate database on startup")
    allow_schema_ahead = BooleanField("Allow database version newer than program version")
    cookie_secure = BooleanField("Send session cookie over HTTPS only")
    mail_host = StringField("SMTP server", validators=[Optional(), Length(max=200)])
    mail_port = IntegerField("Port", validators=[Optional(), NumberRange(min=1, max=65535)], default=587)
    mail_user = StringField("Username", validators=[Optional(), Length(max=200)])
    mail_password = PasswordField("Password / authorization code", validators=[Optional(), Length(max=200)])
    mail_from = StringField("Sender email", validators=[Optional(), Email(), Length(max=200)])
    mail_use_ssl = BooleanField("Use SSL (port 465)")
    mail_use_tls = BooleanField("Use STARTTLS (port 587)")
    admin_email = StringField("Admin email", validators=[Optional(), Email(), Length(max=200)])
    submit = SubmitField("Save settings")

    def validate_timezone(self, field):
        """Validate that the IANA timezone name is valid."""
        if not is_valid_timezone(field.data):
            raise ValidationError("Invalid timezone name; enter an IANA name such as Asia/Shanghai")


# built-in background gallery (one-to-one with static/backgrounds/ and themes.css selectors)
BG_STYLE_CHOICES = [
    ("bg1", _l("BG 1")),
    ("bg2", _l("BG 2")),
    ("bg3", _l("BG 3")),
    ("bg4", _l("BG 4")),
    ("bg5", _l("BG 5")),
    ("bg6", _l("BG 6")),
    ("bg7", _l("BG 7")),
    ("bg8", _l("BG 8")),
    ("bg9", _l("BG 9")),
    ("bg10", _l("BG 10")),
    ("vdysjx", _l("Ink Wash")),
    ("bg13", _l("Lake View")),
    ("classic", _l("Classic")),
    ("custom", _l("Custom Image")),
]


class SiteSettingForm(FlaskForm):
    site_name = StringField("Site name", validators=[DataRequired(), Length(max=100)])
    bg_style = SelectField("Background style", choices=BG_STYLE_CHOICES, default="bg1")
    bg_custom = StringField(
        "Custom background image URL",
        validators=[Optional(), Length(max=500)],
        description="Effective when 'Custom image' is selected for bg_style; accept /static/... or http(s)://",
    )
    bg_upload = FileField(
        "Upload custom background image",
        validators=[
            Optional(),
            FileAllowed(["jpg", "jpeg", "png", "webp"], "Only jpg/jpeg/png/webp are supported"),
            FileSize(max_size=10 * 1024 * 1024),
        ],
    )
    logo_upload = FileField(
        "Upload site Logo",
        validators=[
            Optional(),
            FileAllowed(["jpg", "jpeg", "png", "webp"], "Only jpg/jpeg/png/webp are supported"),
            FileSize(max_size=2 * 1024 * 1024),
        ],
    )
    comments_enabled = BooleanField("Enable comments")
    rss_enabled = BooleanField("Enable RSS")
    atom_enabled = BooleanField("Enable Atom")
    sidebar_style = SelectField(
        "Category style",
        choices=[("book", "Book tree"), ("classic", "Classic simple")],
        default="book",
    )
    submit = SubmitField("Save")


class AboutForm(FlaskForm):
    """About-me form: avatar/email/GitHub/homepage/bio, stored in the about_profile table"""

    avatar_upload = FileField(
        "Upload avatar",
        validators=[
            Optional(),
            FileAllowed(["jpg", "jpeg", "png", "webp"], "Only jpg/jpeg/png/webp are supported"),
            FileSize(max_size=2 * 1024 * 1024),
        ],
    )
    avatar_url = StringField("Avatar image URL", validators=[Optional(), Length(max=500)])
    avatar_clear = BooleanField("Clear current avatar")
    about_nickname = StringField("Nickname", validators=[Optional(), Length(max=100)])
    about_email = StringField("Email", validators=[Optional(), Email(), Length(max=200)])
    about_github = StringField("GitHub URL", validators=[Optional(), Length(max=200)])
    about_homepage = StringField("Homepage", validators=[Optional(), Length(max=200)])
    about_bio = TextAreaField("Biography", validators=[Optional(), Length(max=2000)])
    submit = SubmitField("Save")


class CategoryForm(FlaskForm):
    cat_name = StringField("Category name", validators=[DataRequired(), Length(max=60)])
    tag_text = StringField("Tags", validators=[Optional(), Length(max=60)])
    submit = SubmitField("Add category")


class ArticleForm(FlaskForm):
    title = StringField("Title", validators=[DataRequired(), Length(max=500)])
    content = TextAreaField("Content", validators=[DataRequired()])
    status = SelectField("Status", choices=[("draft", "Draft"), ("publish", "Published")], default="draft")
    category_id = SelectField("Category", coerce=int, validators=[Optional()])
    seo_description = StringField("SEO description", validators=[Optional(), Length(max=300)])
    seo_keywords = StringField("SEO keywords", validators=[Optional(), Length(max=300)])
    submit = SubmitField("Save")


class BannerForm(FlaskForm):
    banner_img = FileField(
        "Carousel image",
        validators=[
            Optional(),
            FileAllowed(["jpg", "jpeg", "png", "gif"], "Only jpg/jpeg/png/gif are supported"),
            FileSize(max_size=10 * 1024 * 1024),
        ],
    )
    link_url = StringField("Link URL", validators=[Optional(), Length(max=500)])
    title = StringField("Title", validators=[Optional(), Length(max=100)])
    desc_text = StringField("Description", validators=[Optional(), Length(max=200)])
    sort_num = IntegerField("Sort order", validators=[Optional(), NumberRange(min=0)], default=0)
    submit = SubmitField("Save")


class UploadImageForm(FlaskForm):
    image = FileField(
        "Image",
        validators=[
            DataRequired(),
            FileAllowed(["jpg", "jpeg", "png", "gif"], "Only jpg/jpeg/png/gif are supported"),
            FileSize(max_size=10 * 1024 * 1024),
        ],
    )


class CommentForm(FlaskForm):
    username = StringField("Username", validators=[Optional(), Length(max=50)])
    content = TextAreaField("Content", validators=[DataRequired(), Length(max=2000)])


class ReplyForm(FlaskForm):
    username = StringField("Username", validators=[Optional(), Length(max=50)])
    content = TextAreaField("Content", validators=[DataRequired(), Length(max=2000)])
