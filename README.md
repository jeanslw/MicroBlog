# Blog System Deployment Documentation

Built with Flask 3.1, it features article publishing and management, Markdown uploads, code highlighting, image uploads, comments and likes, article categories, a banner carousel, and bilingual support (Chinese/English). 
The UI rocks a glassmorphism transparent style with awesome dynamic backgrounds (aurora / starry sky / flowing light / bubbles / classic). There's a floating color palette button at the bottom right to switch styles with one click, and your choice is saved in localStorage. 
All static resources are loaded locally, it supports SQLite and MySQL, and comes with ~~301~~ 443 automated tests built in.

[![Releases](https://img.shields.io/github/v/release/jeanslw/MicroBlog?style=flat-square&label=Release)](https://github.com/jeanslw/MicroBlog/releases/latest)
[![CI Pipeline](https://github.com/jeanslw/MicroBlog/actions/workflows/ci.yml/badge.svg)](https://github.com/jeanslw/MicroBlog/actions/workflows/ci.yml)
[![Security Check](https://github.com/jeanslw/MicroBlog/actions/workflows/security.yml/badge.svg)](https://github.com/jeanslw/MicroBlog/actions/workflows/security.yml)
[![Last Commit](https://img.shields.io/github/last-commit/jeanslw/MicroBlog?style=flat-square&label=Last%20Commit)](https://github.com/jeanslw/MicroBlog/commits/main/)
[![Docker Tag](https://img.shields.io/docker/v/jeanslw/microblog/latest?label=version&logo=docker)](https://hub.docker.com/r/jeanslw/microblog/tags)
[![Docker Pulls](https://img.shields.io/docker/pulls/jeanslw/microblog)](https://hub.docker.com/r/jeanslw/microblog)
[![framework](https://img.shields.io/badge/Flask-3.1.0+-777BB4?logo=Flask&logoColor=white)](https://flask.palletsprojects.com)

> **[Chinese](README_ZH-CN.md)**

![Overview](docs/Images/MyBlog.png)

![Overview](docs/Images/MyBlog_Admin_Panel.png)

---

## 1. Features

| Module | Features |
|--------|----------|
| Article Management | Markdown editor / Markdown article upload, code highlighting (Prism), draft/publish status management |
| Comment Interaction | Article comments, replies, IP spam-like prevention |
| Category Navigation | Article category classification, sidebar category filtering |
| RSS Subscription | RSS 2.0 / Atom subscription |
| Search Function | Full-site article search functionality |
| Banner Carousel | Backend banner management, image upload & sorting |
| Internationalization | Chinese/English auto-switching, follows browser language, dropdown manual switch |
| UI Theme | Glassmorphism transparent UI, 12 built-in 1920x1080 HD background images, one-click switch via floating palette; custom background can be uploaded or set by URL in the admin panel; choice remembered in localStorage |
| Security | CSRF protection, HTML sanitization against XSS (nh3), login brute-force protection, email-based password recovery, secure sessions, image decompression bomb protection |
| Database | SQLAlchemy ORM, seamless SQLite/MySQL switching |
| Testing | pytest ~~301~~ 443 tests covering auth/blog/comments/security/i18n |

## 2. Requirements

| Component | Version | Description |
|-----------|---------|-------------|
| Python | 3.11+ | Runtime |
| MySQL | 5.7+ / 8.0+ (optional) | Production database; SQLite can be used for dev/test instead |
| pip | latest | Python package manager |
| Docker | 20.10+ (optional) | Containerized deployment, no env setup needed |
| Docker Compose | v2+ (optional) | Multi-container orchestration |

> **SQLite mode**: No database installation required, works out of the box.
> **Docker mode**: Copy the config template, fill in the database passwords, and one command brings up web + db + nginx — see [Section 3. Quick Start](#3-quick-start).

## 3. Quick Start

### 3.1 Docker Compose (recommended, works out of the box)

Just copy the config template and set the two database passwords — everything else works with defaults.

```bash
# 1) Prepare config
cp .env.docker.example .env.docker
#    Edit .env.docker and set at least:
#      MYSQL_ROOT_PASSWORD=your-strong-password
#      MYSQL_PASSWORD=your-strong-password

# 2) Bring up web + MySQL 8 + Nginx in one command
docker compose --env-file .env.docker --profile full up -d

# 3) Open in your browser
#    Site home   http://localhost
#    Admin entry http://localhost/admin/login
#    Direct test http://127.0.0.1:5000
```

Three orchestration profiles:

| Command | Services | Use case |
|---------|----------|----------|
| `docker compose up -d web` | web only (SQLite, **zero config, no passwords**) | Fastest trial |
| `docker compose --env-file .env.docker --profile mysql up -d` | web + MySQL | You already have an external reverse proxy |
| `docker compose --env-file .env.docker --profile full up -d` | web + MySQL + Nginx | Recommended full stack |

Built-in out-of-the-box guarantees:

- **Readiness orchestration**: a `/healthz` check (verifying both the process and the database) gates startup — web waits until MySQL finishes its first-time initialization, and Nginx only routes traffic after web is healthy. The app also retries the MySQL connection on startup as a fallback.
- **Auto schema & admin**: the app creates tables from its models on startup; MySQL can also import [MySQL/init.sql](MySQL/init.sql) on first boot. Both produce the same schema (columns, defaults, indexes and InnoDB engine), and startup migrations fill in missing indexes on existing databases. If no initial admin password is configured, visit `/admin/setup` and follow the wizard — or set `BLOG_INIT_ADMIN_PWD` in `.env.docker` to auto-create one.
- **Login works over plain HTTP**: the bundled Nginx serves HTTP (port 80) only, so `BLOG_COOKIE_SECURE=false` by default; set it to `true` once you enable HTTPS.
- **Proxy headers preconfigured**: `BLOG_PROXY_XFOR=1`, `BLOG_PROXY_XPROTO=1`, `BLOG_PROXY_XHOST=0`.
- **Pre-start guard**: before `db` starts, `env-check` validates `MySQL/init.sql` and the database passwords — template placeholders or explicitly configured public test passwords abort startup (see `docker compose --profile full logs env-check`); with no `.env.docker` at all it only warns and passes, using the built-in test passwords for local trials.
- **Session key is generated for you**: on first start the `web` container entrypoint writes a random 64-hex key to `./data/.secret_key` on the host and passes it to the app as `BLOG_SECRET_KEY_FILE` (sessions survive container recreation). The publicly known default key from older compose files is ignored, and production refuses to boot with it. Set `BLOG_SECRET_KEY` explicitly only when you need to share one key across instances or migrations.
- Database passwords are for local testing only — **for any public deployment, change** `MYSQL_ROOT_PASSWORD` and `MYSQL_PASSWORD`.
- Persistence: SQLite in `./data`, uploads in `./static`, MySQL in the named volume `microblog-mysql-data`.

Common operations:

```bash
docker compose --env-file .env.docker --profile full logs -f web       # follow logs
docker compose --env-file .env.docker --profile full down               # stop
docker compose --env-file .env.docker --profile full up -d --build      # rebuild after code changes
```

### 3.2 Running locally without Docker (development / debugging)

```bash
python -m venv venv
# Linux / WSL2:
source venv/bin/activate
# Windows:
venv\Scripts\activate
pip install -r requirements.txt

cp app.env.example app.env     # app-side vars template; edit BLOG_SECRET_KEY, BLOG_DB_TYPE, DB credentials, etc.

# Linux / WSL2 (gunicorn, multiple workers)
gunicorn -w 4 -b 127.0.0.1:5000 --access-logfile - --error-logfile - "app:create_app()"

# Windows (gunicorn relies on fork and doesn't support Windows; use waitress)
waitress-serve --listen=127.0.0.1:5000 wsgi:application
```

Open `http://127.0.0.1:5000`. When running behind Nginx you can reuse [nginx/nginx.conf](nginx/nginx.conf) (it forwards the `Host` and `X-Forwarded-*` headers; set `BLOG_PROXY_XFOR=1` and `BLOG_PROXY_XPROTO=1` in `app.env`, and `BLOG_COOKIE_SECURE=false` for plain-HTTP testing). For bare-metal and HTTPS setups see the [Deployment Guide](docs/DEPLOYMENT.md).

## 4. Dependencies

### 4.1 Python Dependencies (requirements.txt)

| Dependency | Version | Purpose |
|------------|---------|---------|
| Flask | 3.1.3 | Web framework |
| Flask-SQLAlchemy | 3.1.1 | ORM and database abstraction |
| SQLAlchemy | 2.0.51 | Core SQL toolkit and ORM |
| Flask-Migrate | 4.0.7 | Database migrations (Alembic wrapper) |
| Flask-WTF | 1.2.1 | Form validation + CSRF protection |
| Flask-Login | 0.6.3 | Session and authentication management |
| Flask-Babel | 4.0.0 | Chinese/English internationalization (i18n) |
| WTForms | 3.2.1 | Form fields and validators |
| email-validator | 2.2.0 | Email field validation |
| PyMySQL | 1.2.0 | MySQL driver |
| cryptography | 50.0.0 | Fernet encryption for sensitive fields |
| gunicorn | 23.0.0 | WSGI server (Docker / Linux production) |
| waitress | 3.0.2 | WSGI server for local runs on Windows (gunicorn doesn't support Windows) |
| python-dotenv | 1.2.2 | Loads the `app.env` file (legacy `.env` still honored) |
| Pillow | 13.0.0 | Image processing (resize/compress/format/protection) |
| nh3 | 0.2.18 | HTML sanitization (XSS prevention, Rust ammonia binding) |
| feedgen | 1.0.0 | RSS/Atom feed generation |
| tzdata | 2026.3 | IANA time zone database |
| pytest | 9.0.3 | Testing framework |
| pytest-cov | 5.0.0 | Test coverage |

> uWSGI users can uncomment `#uwsgi==2.0.31` in [requirements.txt](requirements.txt) before installation; config file [uwsgi.ini](uwsgi.ini) is provided.

### 4.2 Frontend Static Assets (static/lib/)

All JS/CSS files are localized. **No CDN is required after deployment**, fully usable on intranets.

| File | Size | Purpose |
|------|------|---------|
| `bootstrap.min.css` | 228 KB | Bootstrap 5.3 CSS framework |
| `bootstrap.bundle.min.js` | 79 KB | Bootstrap JS (nav/collapse/carousel) |
| `bootstrap-icons.css` | 94 KB | Bootstrap icon library |
| `font-awesome.min.css` | 31 KB | Font Awesome 4.7 icons (EasyMDE toolbar) |
| `easymde.min.js` | 320 KB | Markdown editor |
| `easymde.min.css` | 13 KB | Editor styles |
| `marked.min.js` | 39 KB | Markdown to HTML conversion (v15) |
| `prism.min.js` | 19 KB | Code syntax highlighting |
| `prism-tomorrow.min.css` | 1 KB | Dark code theme |
| `prism-autoloader.min.js` | 6 KB | On-demand language highlighting |

> All `<link>` and `<script>` tags reference local files via `url_for('static', ...)` — zero external links.
> Icon fonts live in `static/lib/fonts/` (bootstrap-icons plus fontawesome-webfont woff2/woff/ttf/svg/eot).
> EasyMDE is initialized with `autoDownloadFontAwesome: false` and Font Awesome is loaded locally, so no maxcdn request is injected at runtime.

## 5. Admin Login & Backend URLs

| Page | URL | Description |
|------|-----|-------------|
| Admin Login | `/admin/login` | Admin login entry point |
| Home | `/` | Article list page |
| New Article | `/article/new` | Login required (Markdown editor) |
| Drafts | `/drafts` | Login required, manage drafts |
| Article List | `/article/manage` | Login required, recall/delete published articles, comment management entry |
| Comment Management | `/comment/manage/<article id>` | Login required, delete comments/replies under an article |
| Site Settings | `/admin/site_setting` | Login required, ~~change site name~~ change site name, logo, background, category style, comment switch and RSS/Atom switches |
| Change Password | `/admin/change_pwd` | Login required |
| Forgot Password | `/admin/forgot` | Enter username + bound email; reset link sent by email (rate-limited) |
| Reset Password | `/admin/reset/<token>` | Set a new password via the email link (token valid 30 minutes) |
| System Settings | `/admin/system_setting` | Login required, time zone, runtime options, admin mailbox and SMTP |
| Login History | `/admin/login_history` | Login required, username / IP / date / result for each sign-in |
| Banner Management | ~~`/banner/list`~~ `/banner/` | Login required, manage banners |
| Language Switch | `/set_lang/zh_CN` or `/set_lang/en` (POST) | ~~Switch Chinese/English~~ One-click Chinese/English toggle (POST + CSRF) |

**First login (choose one):**

- Option 1 (recommended): leave the password unset. After starting the service, visit `http://your-server/admin/login` — when no admin exists ~~you are redirected~~ in development you are redirected to the `/admin/setup` wizard to create the account in the browser. In production, `BLOG_SETUP_TOKEN` must be configured for the web wizard; without it `/admin/setup` returns 403 and `flask create-admin` must be used.
- Option 2: set `BLOG_INIT_ADMIN_PWD` in `app.env` / `.env.docker`; the admin is auto-created on first startup. Log in with `admin` / the password you set.

**Immediately change to a strong password on the "Change Password" page after logging in.**

> `BLOG_INIT_ADMIN_PWD` only takes effect once when the admin table is empty and never overwrites an existing account. When it is unset, the startup log just notes that the admin can be created via the `/admin/setup` wizard — this is expected, not an error.

**Forgot password:** on the login page click "Forgot password" → `/admin/forgot`, enter the admin username **and** the email bound to the account; if both match, an email with a reset link is sent. Prerequisites:

1. Set the admin mailbox at `/admin/system_setting` after logging in.
2. Configure SMTP on the same page and use "Send Test Mail" to verify delivery.
3. The reset link is signed with `BLOG_SECRET_KEY` and expires in 30 minutes (`BLOG_RESET_TOKEN_MAX_AGE`, default 1800s); it becomes invalid immediately once the password is changed. Forgot requests are limited to 5 per 5 minutes per IP, and the response is identical whether or not the account exists (anti-enumeration).

## 6. Internationalization (i18n)

- Supports Chinese (zh_CN) and English (en)
- **Language selection**: follows the browser `Accept-Language` when available, and defaults to English otherwise
- **Manual switch**: ~~dropdown~~ one-click toggle button in the navbar (right side); selection is saved to session and persists across visits
- Translation files are in the `translations/` directory, managed with Flask-Babel
- After modifying translations, recompile: `pybabel compile -d translations`

## 7. Testing

```bash
# Run all tests
pytest

# Run specific module tests
pytest tests/test_blog.py
pytest tests/test_i18n.py

# View coverage
pytest --cov=app
```

~~301~~ 443 tests covering: authentication & brute-force protection, article CRUD, comments & likes, banner management, health checks & MySQL readiness waits, security (XSS sanitization/CSRF/host allowlist/path validation), i18n language switching, structured logging/request tracing, data models, and more.

## 8. Security Features

| Feature | Implementation |
|---------|---------------|
| CSRF Protection | Flask-WTF global CSRF, all POST forms auto-include token |
| XSS Prevention | nh3 whitelist HTML sanitization (raw content stored, sanitized on display) |
| Password Security | ~~Werkzeug pbkdf2:sha256~~ Werkzeug scrypt hash storage (default) |
| Brute-Force Protection | IP + username failure counting with lockout |
| Password Recovery | Email-based reset: signed token (30 min TTL, single-use), 5 requests / 5 min rate limit, identical responses prevent account enumeration |
| Secure Sessions | HttpOnly + SameSite=Lax + Secure (production) |
| Upload Security | Type/size validation, UUID renaming, double-extension prevention, Pillow decompression bomb protection |
| Hotlink Protection | App-layer Referer check for `/uploads/banner/` and `/uploads/image/` |
| Observability | JSON structured logs for ELK/Loki with `X-Request-ID` tracing, slow-request/slow-query probes, rotating `logs/app.log` (console + file) |
| Error Hiding | Production mode hides exception traces, returns generic error page |

## 9. Directory Permissions

```bash
# Ensure upload directories are writable (auto-created on first startup)
mkdir -p uploads/banner uploads/image
chmod 755 uploads/banner uploads/image

# SQLite mode requires writable data/ (auto-created on first startup)
mkdir -p data
chmod 755 data
```
## Related Documentation

| Document | Description |
|----------|-------------|
| [Deployment Guide](docs/DEPLOYMENT.md) | Quick start + full deployment (bare-metal, Docker Compose, HTTPS) |
| [FAQ](docs/FAQ.md) | Frequently asked questions & troubleshooting |
| [Project Architecture](docs/ARCHITECTURE.md) | Codebase structure, entry points & module layout |
| [Admin Guide](docs/ADMIN_GUIDE.md) | Admin panel tour, backups, schema migrations & maintenance mode |
| [Contributing Guide](CONTRIBUTING.md) | Bug reporting, code contribution workflow & commit conventions; release rules see [Version Management](CONTRIBUTING.md#5-version-management) |

## Contact
- Issues & PRs: [GitHub Issues](https://github.com/jeanslw/MicroBlog/issues)
- Email: jeanslw@gmail.com
