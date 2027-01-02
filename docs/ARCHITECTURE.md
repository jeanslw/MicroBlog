# Project Architecture

Directory and module layout of the MicroBlog codebase, including entry points, Flask app factory modules, templates and static assets.

```
MicroBlog/
├── run.py                         # Development entry
├── wsgi.py                        # WSGI deployment entry
├── uwsgi.ini                      # uWSGI config (bare-metal Linux)
├── Dockerfile                     # Docker image build
├── docker-compose.yml             # Multi-container orchestration (web + db + nginx)
├── .dockerignore
├── app.env.example                # Bare-metal env vars template (app side; runtime file: app.env)
├── .env.docker.example            # Docker Compose vars template
├── config.py                      # Config (secret key / db type / debug / i18n)
├── babel.cfg                      # Babel extraction configuration
├── requirements.txt               # Python dependencies
├── pytest.ini                     # pytest configuration
├── ruff.toml / mypy.ini           # Lint / type-check configuration
├── data/                          # SQLite database directory (auto-created)
├── uploads/                       # Uploaded images (banner / image)
│   ├── banner/
│   └── image/
├── nginx/
│   └── nginx.conf                 # Nginx reverse proxy config (for Docker)
├── MySQL/
│   └── init.sql                   # Manual schema script (matches the models)
├── translations/                  # i18n translation files
│   ├── messages.pot               # Babel extraction template
│   ├── en/LC_MESSAGES/            # English (.po source + .mo compiled)
│   └── zh_Hans_CN/LC_MESSAGES/    # Chinese (Simplified)
├── app/
│   ├── __init__.py                # Flask app factory + error handling + global context
│   ├── database.py                # DB initialization + admin/site config auto-creation
│   ├── extensions.py              # db / login_manager / csrf / logging / brute-force protection
│   ├── models.py                  # SQLAlchemy models (Admin/Article/Comment etc.)
│   ├── forms.py                   # Flask-WTF form classes (article/category/login/upload etc.)
│   ├── utils.py                   # HTML sanitization, text extraction, image processing, path utils
│   ├── timeutil.py                # UTC time format, legacy conversion, time zone list
│   ├── settings.py                # System settings lookup and runtime config overrides
│   ├── crypto.py                  # Fernet encryption for sensitive fields
│   ├── mail.py                    # SMTP mail sending
│   ├── observability.py           # Structured logging / request tracing
│   ├── blog/                      # Blog module (browse/publish/edit/delete)
│   │   ├── routes.py              # Routes
│   │   └── queries.py             # ORM query layer
│   ├── admin/                     # Admin module (login/password/site settings/image upload)
│   │   └── routes.py
│   ├── banner/                    # Banner module (manage/upload)
│   │   └── routes.py
│   ├── comment/                   # Comment & like module
│   │   └── routes.py
│   └── main/                      # General routes (language switch/robots.txt)
│       └── routes.py
├── templates/                     # Jinja2 templates
│   ├── base.html                  # Common layout (navbar/footer/background layer/theme switcher/i18n toggle)
│   ├── error.html                 # Generic error page (404/500 etc.)
│   ├── blog/                      # Index/detail/edit/drafts
│   ├── admin/                     # Login/password/site settings
│   └── banner/                    # Banner management
└── static/
    ├── favicon.ico
    ├── css/
    │   └── themes.css             # Background library + glassmorphism UI + style switcher
    ├── js/
    │   ├── theme-switcher.js      # Background style switching (localStorage persistence)
    │   ├── cursor-effect.js
    │   ├── flash-toast.js
    │   ├── lang-toggle.js         # One-click language toggle (POST + CSRF)
    │   └── local-time.js
    ├── backgrounds/               # Built-in background image library (12 HD images)
    └── lib/                       # Local third-party libs (10 JS/CSS files + fonts, listed in the README dependency table)
```

Removed or moved: ~~`app/banner/queries.py`~~ (deleted), ~~`static/banner/`~~ and ~~`static/uploads/`~~ → root `uploads/banner/` and `uploads/image/`, ~~9 files~~ in `static/lib/` → 10 JS/CSS files, ~~i18n dropdown~~ → one-click toggle button.

For how to run and configure the application, see the [README](../README.md) and the [Deployment Guide](DEPLOYMENT.md).

---

Related: [README](../README.md) · [Deployment Guide](DEPLOYMENT.md) · [FAQ](FAQ.md)
