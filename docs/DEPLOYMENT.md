# Deployment Guide

Covers everything needed to run MicroBlog — from a 3-step bare-metal quick start to full Docker Compose production deployment. For features and overview, see the [README](../README.md).

## 1. Quick Deployment

### 1.1 Bare-Metal Quick Start (SQLite, 3 steps)

```bash
# 1. Install dependencies
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2. Configure environment
export BLOG_SECRET_KEY="$(python -c 'import secrets;print(secrets.token_hex(32))')"
export BLOG_INIT_ADMIN_PWD='your-strong-password'

# 3. Start (dev server)
python run.py
# Visit http://127.0.0.1:5000, admin at http://127.0.0.1:5000/admin/login
```

> For production use a WSGI server: gunicorn on Linux/WSL2, waitress on Windows — see [2.5 Start the Service](#25-start-the-service).
> The app starts fine without `BLOG_INIT_ADMIN_PWD`; the first visit to `/admin/login` redirects to the `/admin/setup` wizard to create the admin. In production set the `BLOG_SETUP_TOKEN` admission token (see the variable table below), otherwise the web wizard is disabled.

### 1.2 Docker One-Command Start (recommended for production)

Just copy the config template and set the two MySQL passwords — everything else works with defaults:

```bash
# 1. Prepare variables
cp .env.docker.example .env.docker
# Edit .env.docker: only MYSQL_ROOT_PASSWORD / MYSQL_PASSWORD must be changed
# (BLOG_SECRET_KEY and BLOG_INIT_ADMIN_PWD can stay empty: the former is generated
#  automatically on first boot and persisted to ./data/.secret_key,
#  the latter is replaced by the setup wizard)

# 2. Start (web + db + nginx)
docker compose --env-file .env.docker --profile full up -d

# 3. Access
# Home:    http://localhost/
# Admin:   http://localhost/admin/login (redirects to /admin/setup when no admin exists)
# Health:  http://localhost/healthz
```

> A pre-start `env-check` guard runs first: it **aborts startup** when the two passwords are still the template placeholder (`please-change-to-strong-password`; the legacy Chinese placeholder `请替换为强密码` is also recognized) or explicitly set to the public test passwords — inspect the reason with `docker compose --profile full logs env-check` (`up -d` does not print that container's output). With no `.env.docker` at all it only warns and passes, reusing the built-in test passwords of the `db` service for local trials.

> Just want the fastest trial without MySQL: `docker compose up -d web` (SQLite, zero config, no .env.docker needed) and open `http://127.0.0.1:5000`.

## 2. Detailed Deployment

### 2.1 Get the Code

```bash
git clone https://github.com/jeanslw/MicroBlog.git /opt/MicroBlog
cd /opt/MicroBlog
```

### 2.2 Install Python Dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate   # Linux/Mac
# .venv\Scripts\activate    # Windows

pip install -r requirements.txt
```

### 2.3 Configuration (via Environment Variables)

All configuration is injected via environment variables — **`config.py` does not need editing**. On bare metal / local runs, put them in the app-side config file `app.env` (loaded by python-dotenv):

```bash
cp app.env.example app.env     # then edit the entries (Windows: Copy-Item app.env.example app.env)
```

> The legacy file name `.env` is still read for backward compatibility (only when `app.env` is absent, with a migration warning); use `app.env` for new deployments.
> Docker deployments use the **orchestration-side** `.env.docker` instead — the two files are fully independent, see [2.6.2 Prepare the Variables File](#262-prepare-the-variables-file).

Common variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `BLOG_SECRET_KEY` | (auto-generated in Docker) | Session/CSRF secret. In Docker just leave it empty: the entrypoint generates a random 64-hex key on first boot and persists it to `./data/.secret_key` on the host (passed to the app as `BLOG_SECRET_KEY_FILE`, so sessions survive container recreation). Bare-metal / serverless with `BLOG_ENV=production` must set it explicitly or the app refuses to start; the historical public default key is rejected in production as well |
| `BLOG_ENV` | `development` | In `production`, Secure Cookie is enabled by default (override with `BLOG_COOKIE_SECURE`) |
| `BLOG_DEBUG` | `False` | Debug mode (keep False in production) |
| `BLOG_COOKIE_SECURE` | dev `false` / prod `true` | Whether the session cookie is HTTPS-only; **set `false` for plain-HTTP debugging / the bundled nginx**, set back to `true` once HTTPS is enabled |
| `BLOG_CANONICAL_URL` | (none) | Fixed external site URL (e.g. `https://blog.example.com`) used in password-reset emails/RSS/sitemap; prevents Host header injection |
| `BLOG_TRUSTED_HOSTS` | (none, no check) | Host allowlist, comma-separated; requests with non-listed Host get 400. Set to the real domain in production |
| `BLOG_PROXY_XFOR` / `BLOG_PROXY_XPROTO` / `BLOG_PROXY_XHOST` | `0` / `0` / `0` | Behind a reverse proxy set the first two to `1` (real IP/proto); keep `XHOST` at `0` because nginx forwards the Host header |
| `BLOG_DB_TYPE` | `sqlite` | `sqlite` or `mysql`; when set to `mysql` with missing connection fields the app refuses to start (no silent fallback) |
| `BLOG_MYSQL_HOST` / `BLOG_MYSQL_USER` / `BLOG_MYSQL_PWD` / `BLOG_MYSQL_DB` | - | MySQL connection info |
| `BLOG_SQLITE_PATH` | `data/microblog.db` | SQLite file path; the app refuses to start (with fix instructions) when its directory is not writable, e.g. a serverless read-only code dir — see [2.7 Deploying to Vercel](#27-deploying-to-vercel-serverless-demo-only) |
| `BLOG_AUTO_MIGRATE` | `true` | Schema migration mode: `true` applies pending migrations automatically on startup; `false` is manual mode — the site enters maintenance (503) when migrations are pending and an admin applies them from the admin "Migrate Database" page, see [2.8 Upgrading and Schema Migrations](#28-upgrading-and-schema-migrations) |
| `BLOG_PAGE_SIZE` | `10` | Articles per page |
| `BLOG_STATIC_MAX_AGE` | `0` | Static file cache seconds (compose template defaults to 43200) |
| `BLOG_SESSION_LIFETIME` | `86400` | Session lifetime in seconds (default 24h; applies to the admin login session) |
| `BLOG_INIT_ADMIN_USER` | `admin` | Admin username created on first startup |
| `BLOG_INIT_ADMIN_PWD` | (none) | Auto-created admin password, takes effect only once when the admin table is empty; **leave empty and create the admin via the `/admin/setup` wizard on first visit** |
| `BLOG_SETUP_TOKEN` | (none) | Setup-wizard admission token: in production `/admin/setup` without a token redirects to the URL with the token, and a wrong token returns 403; when empty the web wizard is disabled and `flask create-admin` must be used. Safe to remove after setup |
| `BLOG_GIF_MAX_FRAMES` | `200` | Frame cap for animated GIF uploads: frames are processed one by one in memory; uploads exceeding the cap are rejected |
| `BLOG_GIF_MAX_FRAME_HEIGHT` | `10000` | Per-frame height cap for animated GIF uploads: very tall frames decode into large memory buffers; uploads exceeding the cap are rejected |
| `BLOG_GIF_MAX_TOTAL_PIXELS` | `120000000` | Total decoded pixel budget for animated GIF uploads; uploads exceeding the cap are rejected |
| `BLOG_MYSQL_TLS_MODE` | `verify-identity` | TLS mode for MySQL backup/restore CLI: `verify-identity`, `verify-ca`, `preferred`, `required`, `disabled` |
| `BLOG_MYSQL_SSL_CA` | (none) | CA certificate path for MySQL backup/restore CLI |
| `BLOG_MYSQL_TLS_ALLOW_DISABLED` | `false` | Explicit opt-in required when `BLOG_MYSQL_TLS_MODE=disabled` |
| Mail settings | - | SMTP and admin mailbox are configured in the admin System Settings page; not read from environment variables |
| Runtime options | - | The admin System Settings page overrides log level, slow-request threshold, page size and others; unset values fall back to the variables above |
| `BLOG_RESET_TOKEN_MAX_AGE` | `1800` | Password-reset link lifetime in seconds (default 30 minutes) |
| `BLOG_LOG_DIR` | `logs` | Log directory (console + rotating `app.log`, 10MB × 5; `/app/logs` inside Docker) |
| `BLOG_LOG_FORMAT` | `auto` | `auto` (JSON in production / text in dev & test), `json` (for ELK/Loki), `text` |
| `BLOG_SLOW_REQUEST_MS` / `BLOG_SLOW_QUERY_MS` | `500` / `200` | Slow request / slow query warning thresholds in milliseconds |

Linux example:

```bash
export BLOG_ENV=production
export BLOG_SECRET_KEY="$(python -c 'import secrets;print(secrets.token_hex(32))')"
export BLOG_DB_TYPE=sqlite
export BLOG_INIT_ADMIN_USER=admin
export BLOG_INIT_ADMIN_PWD='your-strong-password'
```

Windows PowerShell example:

```powershell
$env:BLOG_ENV = "production"
$env:BLOG_SECRET_KEY = -join ((48..57)+(65..90)+(97..122) | Get-Random -Count 64 | % {[char]$_})
$env:BLOG_DB_TYPE = "sqlite"
$env:BLOG_INIT_ADMIN_PWD = "your-strong-password"
```

#### Option A: SQLite (recommended for dev/test)

No extra config needed — just set `BLOG_DB_TYPE=sqlite`. On first startup the schema is created in `data/`; create the admin via `BLOG_INIT_ADMIN_PWD` or leave it empty and use the `/admin/setup` wizard (make sure `data/` is writable).

#### Option B: MySQL (recommended for production)

1. Install MySQL and create the database:

```sql
CREATE DATABASE microblog DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```

2. Set environment variables:

```bash
export BLOG_DB_TYPE=mysql
export BLOG_MYSQL_HOST=localhost
export BLOG_MYSQL_USER=root
export BLOG_MYSQL_PWD='your-mysql-password'
export BLOG_MYSQL_DB=microblog
export BLOG_INIT_ADMIN_PWD='your-admin-password'
```

3. Import schema (optional, equivalent to the app's own table creation):

```bash
mysql -u root -p microblog < MySQL/init.sql
```

### 2.4 Manual Schema Init SQL (for MySQL users)

Use [`MySQL/init.sql`](../MySQL/init.sql) directly (identical to the app-created schema, includes indexes, charset, and field lengths):

```bash
mysql -uroot -p < MySQL/init.sql
```

> ⚠️ **MySQL strict mode is recommended in production** to avoid silent data truncation.

**Key field lengths** (identical in init.sql and app/models.py; do not shrink when creating tables manually):

| Field | Length | Reason |
|-------|--------|--------|
| `admin.password` | VARCHAR(255) | ~~Werkzeug 3.x pbkdf2:sha256:600000 hash ~102 chars~~ Werkzeug 3.x scrypt hash ~162 chars |
| `banner.img_path` | VARCHAR(500) | Upload path includes UUID + secure_filename |
| `article.content` | MEDIUMTEXT | Article body; TEXT is only 64KB, MEDIUMTEXT is 16MB |
| `article.title` | VARCHAR(500) | Long-title compatibility |

### 2.5 Start the Service

**For dev/test:**

```bash
python run.py
# Listens on http://127.0.0.1:5000
```

**Production options:**

```bash
# Option 1: gunicorn (Linux / WSL2, bundled in the Docker image;
# all workers share the same BLOG_SECRET_KEY)
# Bind to loopback when nginx runs on the same host; use 0.0.0.0 only for direct exposure
gunicorn -w 4 -b 127.0.0.1:5000 --access-logfile - --error-logfile - "app:create_app()"
# The prebuilt WSGI entry point also works: gunicorn -w 4 -b 127.0.0.1:5000 wsgi:application

# Option 2: uWSGI (Linux; uWSGI builds from source and needs gcc and libc6-dev; uncomment #uwsgi==2.0.31 in requirements.txt before pip install -r requirements.txt)
uwsgi --ini uwsgi.ini

# Option 3: waitress (cross-platform, for production/testing on Windows; already in requirements.txt)
waitress-serve --listen=127.0.0.1:5000 wsgi:application
```

> **Behind nginx or another reverse proxy**: set `BLOG_PROXY_XFOR=1`, `BLOG_PROXY_XPROTO=1` (keep `BLOG_PROXY_XHOST=0`)
> and make sure the proxy forwards the `Host` and `X-Forwarded-*` headers (you can reuse [nginx/nginx.conf](../nginx/nginx.conf)).
> Plain-HTTP testing also requires `BLOG_COOKIE_SECURE=false`, otherwise the session cookie is never sent back after login.
> In MySQL mode the app waits for the database to become ready on startup (probes every 3s, up to 90s) — no extra sleep script needed.

#### 2.5.1 uWSGI with nginx (optional)

The default setup is HTTP proxying: `uwsgi.ini` serves plain HTTP on port 5000 and nginx keeps using `proxy_pass` — no changes needed. Switching to the uwsgi protocol only touches two files:

1. `uwsgi.ini`: comment out `http = 0.0.0.0:5000` and uncomment `socket = 0.0.0.0:5000`
2. `nginx/nginx.conf`: in `location /` and `location = /healthz` (plus the 443 block when HTTPS is enabled),
   comment out the `proxy_*` lines and uncomment `include uwsgi_params;` / `uwsgi_pass`

Health checks work identically in both modes and are independent of the WSGI server:

- The app's `/healthz` bypasses the Host allowlist and the maintenance gate, so it behaves the same under any server
- `uwsgi.ini` always opens the probe port `http-socket = 127.0.0.1:5001` (HTTP protocol): once you switch to the uwsgi protocol, port 5000 speaks the binary uwsgi protocol and curl no longer works there — the Docker healthcheck then probes 5001 automatically (the Dockerfile has a dual-port fallback)
- For bare-metal probes use `curl http://127.0.0.1:5001/healthz`

To switch to uWSGI inside the container: add `libc6-dev` to the system packages and uncomment `#uwsgi==2.0.31` in `requirements.txt`, then change `CMD` to
`["uwsgi", "--ini", "uwsgi.ini"]`; the paths and probe port in `uwsgi.ini` work for both bare metal and containers.
In a bare-metal virtualenv, uncomment `#uwsgi==2.0.31` in `requirements.txt`, run `pip install -r requirements.txt`, and start uwsgi from the venv (the uwsgi binary then comes from the venv), so no `virtualenv` setting is needed.

### 2.6 Docker Compose Deployment (recommended for production)

#### 2.6.1 Server Preparation (first deployment)

```bash
# Install Docker + Compose plugin
curl -fsSL https://get.docker.com | sh
sudo systemctl enable --now docker
sudo usermod -aG docker $USER   # passwordless docker, requires relogin
```

#### 2.6.2 Prepare the Variables File

```bash
cp .env.docker.example .env.docker
vim .env.docker
```

Variables in `.env.docker` fall into three groups (**only the two MySQL passwords are required to start**):

| Group | Variable | Description |
|-------|----------|-------------|
| **Required** | `MYSQL_ROOT_PASSWORD` | MySQL root password — set a strong one |
| **Required** | `MYSQL_PASSWORD` | Password for the `blog` app user — set a strong one (the app connection picks it up automatically) |
| Optional (best left empty) | `BLOG_SECRET_KEY` | Leave it empty: the web container auto-generates a random 64-hex key on first boot and persists it to `./data/.secret_key` (the public default key injected by older compose files is ignored). Set it with `python -c "import secrets;print(secrets.token_hex(32))"` only when you need to share one key across instances |
| Recommended for public | `BLOG_CANONICAL_URL` / `BLOG_TRUSTED_HOSTS` | Your real domain; prevents Host header injection |
| Optional | `BLOG_DB_TYPE` | Defaults to `mysql`; set `sqlite` to run without the db service |
| Optional | `BLOG_INIT_ADMIN_PWD` | Empty = create the admin via the `/admin/setup` wizard; a password auto-creates it on first boot (once only) |
| Optional | `BLOG_SETUP_TOKEN` | Web-setup admission token: in production `/admin/setup` without a token redirects to the URL with the token, and a wrong token returns 403; when empty the web wizard is disabled and `flask create-admin` must be used |
| Optional | `BLOG_COOKIE_SECURE` | Defaults to `false` (bundled nginx is plain HTTP); set `true` after enabling HTTPS |
| Optional | `WEB_PORT` | Host-side port for direct web access, default `5000`, bound to `127.0.0.1` only |

> `BLOG_PROXY_XFOR/XPROTO/XHOST` already have correct compose defaults (1/1/0) — no change needed.

#### 2.6.3 Startup Modes

**A. Full mode (web + db + nginx, recommended for production)**

```bash
docker compose --env-file .env.docker --profile full up -d
```
- Access: `http://localhost` (via nginx, port 80)
- Direct Flask (host loopback only): `http://127.0.0.1:5000`

**B. web + db only (no nginx, for internal/debug/external proxy)**

```bash
docker compose --env-file .env.docker --profile mysql up -d
```
- Access: `http://127.0.0.1:5000` (bound to the host loopback only; add your own proxy or change the compose port mapping to expose it)

**C. web only (single SQLite container, simplest, zero config)**

```bash
# No .env.docker and no --no-deps needed (the db dependency is ignored
# automatically when its profile is not enabled; requires Compose v2.20+)
docker compose up -d web
```
- Access: `http://127.0.0.1:5000`; the database file lives in `./data/microblog.db` on the host
- Note: compose implicitly reads a root-level `.env`, but the app-side config file is now `app.env` and is **never read by compose**. Only a leftover legacy `.env` (e.g. containing `BLOG_DB_TYPE=mysql`) can still skew this mode — delete it, or pass `--env-file` pointing to a file containing only `BLOG_DB_TYPE=sqlite`

#### 2.6.4 Container Architecture

```
┌──────────────────────────────────────────────────┐
│  Host                                            │
│  ┌──────────┐   ┌──────────┐   ┌─────────────┐  │
│  │  nginx   │──▶│   web    │──▶│     db      │  │
│  │  :80     │   │  :5000   │   │  :3306      │  │
│  └──────────┘   └──────────┘   └─────────────┘  │
│       │              │                │          │
│       │              │                ▼          │
│       │              │          ┌──────────┐     │
│       │              │          │  volume  │     │
│       │              │          │ mysql-db │     │
│       │              │          └──────────┘     │
│       │              ▼                            │
│       │         ┌──────────┐                      │
│       │         │ ./data   │ (SQLite persistence)│
│       │         │ ./static │ (uploads persistence)│
│       │         └──────────┘                      │
│       ▼                                            │
│   ./static (served directly by nginx)             │
└──────────────────────────────────────────────────┘
```

#### 2.6.5 Health Checks, Startup Order & Directory Permissions

The orchestration includes these guarantees out of the box — no custom wait scripts required:

| Mechanism | Behavior |
|-----------|----------|
| `/healthz` probe | The web container health check calls `GET /healthz`; the app runs `SELECT 1` and returns 200 on success or 503 if the database fails. This path is exempt from the Host allowlist |
| db health check | MySQL container uses `mysqladmin ping` and auto-imports [MySQL/init.sql](../MySQL/init.sql) on first boot; the app also creates tables from its models and fills in missing indexes |
| Startup order | web `depends_on` db being healthy (ignored automatically in SQLite mode); nginx only routes traffic once web is healthy |
| App-level wait | On startup the web app waits until MySQL accepts connections (probe every 3s, up to 90s) before creating tables/initializing — no skipped initialization due to slow MySQL first boot |
| Mount permissions | The container entrypoint [docker-entrypoint.sh](../docker-entrypoint.sh) fixes ownership of `./data`, `./uploads/banner`, `./uploads/image`, and `./backups`, then drops privileges — the root-owned bind-mount problem on native Linux Docker is handled automatically |

Verify the probe manually:

```bash
curl http://localhost/healthz        # via nginx, expect {"status":"ok"}
curl http://127.0.0.1:5000/healthz   # direct to web
```

#### 2.6.6 Common Operations

```bash
# View logs
docker compose logs -f web
docker compose logs -f db

# Restart a service
docker compose restart web

# Stop and clean up (keep volumes)
docker compose down

# Stop and delete data volumes (DANGER! wipes database)
docker compose down -v

# Rebuild image (after code changes)
docker compose build web
docker compose --env-file .env.docker --profile full up -d
```

#### 2.6.7 Podman (rootless)

The existing `docker-compose.yml` can be reused with Podman. Install `podman` and `podman-compose`, then replace `docker compose` with `podman compose`:

```bash
podman compose --env-file .env.docker --profile full up -d
podman compose --env-file .env.docker --profile full ps
podman compose --env-file .env.docker --profile full down
```

Rootless notes:

- Bind mounts `./data`, `./uploads`, `./backups`, and `./static` must be writable by the host user mapped into the container; use `podman unshare chown -R 0:0 ./data ./uploads ./backups ./static` when the container needs root-owned files.
- On SELinux systems add `:Z` to each bind mount in a local copy of `docker-compose.yml` (for example `./data:/app/data:Z`) before starting the containers.
- Rootless containers cannot bind privileged ports by default. Keep nginx on port 80 with `sysctl net.ipv4.ip_unprivileged_port_start=0`, or change the host mapping in a local compose file to an unprivileged port such as `8080:80`.
- `podman compose` plugin support for profiles and `--env-file` varies by version. If those options are unsupported, install `podman-compose` and use `podman-compose --env-file .env.docker --profile full up -d`, or create a local compose file copy with the chosen services and environment values.
- The default compose port mapping binds only `127.0.0.1`, so rootless startup does not expose the app publicly.

#### ~~2.6.9~~ 2.6.8 First-Deployment Checklist

| Check | Command | Expected |
|-------|---------|----------|
| Container status | `docker compose --env-file .env.docker --profile full ps` | 3 `Up`, web/db show `(healthy)` |
| Web log | `docker compose logs web \| tail -30` | No `ERROR`/`Traceback` |
| Health probe | `curl http://localhost/healthz` | `{"status":"ok"}` |
| Home access | `curl -I http://localhost/` | `HTTP/1.1 200` |
| Admin page | `curl -I http://localhost/admin/login` | `HTTP/1.1 200` (a 302 redirect to `/admin/setup` is also fine when no admin exists) |
| Admin account | After creating the admin via `/admin/setup` in the browser: `docker exec -i microblog-db mysql -uroot -p<PASSWORD> microblog -e "SELECT count(*) FROM admin"` | `count(*) >= 1` (0 before setup is expected) |
| Firewall | `sudo ufw status` | Only 80/443 allowed; 5000/3306 not exposed publicly |

#### ~~2.6.10~~ 2.6.9 Reverse Proxy Domain & HTTPS

The complete HTTPS configuration is **already written and commented out** in [nginx/nginx.conf](../nginx/nginx.conf) and docker-compose.yml — just uncomment, no hand-writing required:

1. Put the certificates in `./nginx/certs/` on the host: `fullchain.pem` (full chain) and `privkey.pem` (private key). This directory is listed in `.gitignore` so certificates can never be committed by accident
2. In the nginx service of `docker-compose.yml`, uncomment `#- "443:443"` and `#- ./nginx/certs:/etc/nginx/certs:ro`
3. In `nginx/nginx.conf`, uncomment the whole 443 server block at the bottom, change its `server_name` to your real domain, and uncomment `#return 301 https://$host$request_uri;` in the port-80 server (HTTP→HTTPS redirect)
4. Set `BLOG_COOKIE_SECURE=true` in `.env.docker` (`BLOG_PROXY_XPROTO=1` is already enabled by compose, so the app correctly detects HTTPS)
5. Recreate: `docker compose --env-file .env.docker --profile full up -d`, then verify with `docker exec microblog-nginx nginx -t`

> The 443 block includes TLS 1.2/1.3, modern cipher suites, and session caching. Security headers (CSP/X-Frame-Options/nosniff/Referrer-Policy/HSTS), static asset caching, and hotlink protection are issued by the application layer (`app/__init__.py`); nginx only does plain proxying — do NOT duplicate `add_header` in nginx (browsers intersect multiple CSP headers).
> When issuing/renewing Let's Encrypt certificates via HTTP-01, temporarily comment the port-80 301 redirect (or use DNS-01).

In production **only expose 80/443**; do NOT expose 5000 (Flask) or 3306 (MySQL) to the public internet (the current compose already binds 5000 to loopback and does not publish 3306).

### 2.7 Deploying to Vercel (serverless, demo only)

Vercel's Python runtime picks up `wsgi.py` at the repository root as the WSGI entrypoint with zero configuration
(no `vercel.json` needed), but the serverless execution model conflicts with this project's
"local disk is persistent" assumption in three ways — **read this before using it for anything real**:

| Platform constraint | Impact on this project |
|---------------------|------------------------|
| Read-only code directory | Inside a function the code directory (Vercel: `/var/task`) is read-only; only `/tmp` is writable. SQLite defaults to `data/microblog.db`, so startup fails with `OSError: [Errno 30] Read-only file system: '/var/task/data'` (logged as "cannot import wsgi.py / Python process exited with status 1"). An external MySQL is mandatory |
| `/tmp` is not persistent | Each instance has its own `/tmp`, wiped when the instance is recycled. Keeping SQLite in `/tmp` is demo-only: articles/settings written by the admin vanish on the next cold start, and concurrent instances do not even share the same file |
| Uploads/backups unavailable | Logo/avatar/background/article images are written under `uploads/` (`uploads/image/`, `uploads/banner/`), which is not writable on Vercel (upload requests return 500); the admin "database backup/restore" feature needs local disk plus `mysqldump` and is equally unusable |

Steps:

1. Provision an **external MySQL** (Vercel does not host databases; any managed instance works as long as Vercel can reach it outbound). With `BLOG_DB_TYPE=mysql` the app never touches local disk
2. In the Vercel project's **Settings → Environment Variables** set:

```bash
BLOG_ENV=production
BLOG_SECRET_KEY=<generate with: python -c "import secrets;print(secrets.token_hex(32))">
BLOG_DB_TYPE=mysql
BLOG_MYSQL_HOST=<external MySQL host>
BLOG_MYSQL_USER=<user>
BLOG_MYSQL_PWD=<password>
BLOG_MYSQL_DB=microblog
BLOG_TRUSTED_HOSTS=<your Vercel domain, e.g. microblog.vercel.app>
BLOG_CANONICAL_URL=https://<your Vercel domain>
```

3. Set Framework Preset to `Other` (or let it auto-detect) and keep Build Command / Output Directory at their defaults — the root `wsgi.py` is detected as the entrypoint
4. After deploying, open `https://<domain>/healthz`; `{"status":"ok"}` means both the app and the database are reachable. Visit `/admin/setup` to create the first admin

> Just want to try it out without a database? Set `BLOG_SQLITE_PATH=/tmp/microblog.db` (data may be lost at any time — **never use this for a real site**).
> Conclusion: Vercel fits a "read-only site + external MySQL" setup. If you need local image uploads, admin backup/restore, or dependency-free SQLite, use [2.6 Docker Compose](#26-docker-compose-deployment-recommended-for-production) or [2.5 Start the Service](#25-start-the-service).

### 2.8 Upgrading and Schema Migrations

The app ships a **versioned schema-migration framework**: structural changes are registered per release number, and on startup the "program version" is compared with the "database version" (the semantically highest row of the `schema_version` history table):

| Comparison | Behaviour |
|------------|-----------|
| Program version **higher** than database version | Apply the missing migrations and append one history row per version (version + applied time + note; visible on the admin "Migrate Database" page) |
| Both **equal** | Nothing to do |
| Database version **higher** than the program version (code rolled back) | **Startup is refused by default** (fail-fast): the boot log clearly says a downgrade was detected — restore the program version matching the database, or roll the database back with the pre-upgrade backup. Controlled scenarios (rolling-upgrade windows where old and new instances coexist, or a short-term rollback whose schema compatibility is confirmed) may temporarily set `BLOG_ALLOW_SCHEMA_AHEAD=true` to allow boot (warning only). The app **never downgrades the database automatically** |

Whether migrations run at startup is controlled by `BLOG_AUTO_MIGRATE` (bare metal: `app.env`; Docker: `.env.docker`):

- **`true` (default)**: pending migrations run on startup. With multiple workers / instances the work is serialised by a database named lock (MySQL `GET_LOCK`) — only one process applies migrations, the others wait and then skip, so nothing is applied twice.
- **`false` (manual mode)**: startup **does not touch the database at all**; as soon as pending migrations are detected the site enters maintenance mode.

Maintenance mode (HTTP 503) in manual mode:

- Every request except static files, `/healthz`, uploaded files, admin login/logout and the migration page receives a 503 upgrade page, which lists the current database version, the target version and the pending migrations
- To proceed: log in at `/admin/login`, open **"Operations & Security" → "Migrate Database"** in the admin sidebar and click "Run migration" (the page reports every version applied); alternatively run `flask init-db` on the server (idempotent: creates tables + applies migrations + ensures default settings and admin)
- Maintenance mode **clears itself** once the migration completes — **no restart needed**: the gate re-checks pending migrations on every request, so any worker reaching any entry point (this worker's admin page, another worker, or the CLI) releases everyone

> **Why maintenance mode exists**: during a structural upgrade the old code may be unable to read the new schema (and vice versa), and even logging in can fail. That is why the three tables used by the login path (`admin`, `login_attempt`, `rate_limit`) **keep their structure across versions**, and the upgrade page reads no business table at all — the "log in → migrate" path therefore works whatever state the database is in.

**Restore isolation (since v1.4.1)**: if a MySQL restore fails and the automatic rollback to the pre-restore snapshot also fails, the site enters restore isolation (HTTP 503) and writes a marker file so the state survives process restarts. Only static files, `/healthz`, uploaded files, admin login/logout and the backup/restore entry points (`/admin/backup`, `/admin/backup/restore/<name>`) remain reachable; sign in and run the restore again (or restore the snapshot manually) to clear the marker.

**SQLite upgrade note for existing deployments (since v1.4.1)**: the default database filename changed from `data/blog.db` to `data/microblog.db`.
When upgrading an existing deployment, do one of the following — otherwise the app will point at a brand-new empty database:
- rename `data/blog.db` to `data/microblog.db` (while the site is stopped);
- or set `BLOG_SQLITE_PATH=data/blog.db` explicitly in `app.env` / compose to keep the old path.

Before upgrading: export a backup from the admin "Database Backup" page and **verify it can be restored** (ideally restore it once in a scratch environment). Note that in manual mode, once the site is in maintenance mode the admin "Database Backup" page is itself gated with a 503 (it is not on the allow-list) — take the backup **before** changing the config or restarting, or use `mysqldump` (MySQL) / copy `data/microblog.db` (SQLite) on the server instead. A failed migration is logged (`database migration failed` with a traceback) and **never blocks startup** — fix the cause (disk space, account privileges, …) and retry; failing to acquire the MySQL named lock (60s wait) is likewise only logged, and a restart or the next request retries.

---

Related: [README](../README.md) · [FAQ](FAQ.md) · [Project Architecture](ARCHITECTURE.md)
