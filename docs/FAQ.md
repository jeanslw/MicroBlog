# Frequently Asked Questions (FAQ)

Troubleshooting and answers for common issues. For setup steps, see the [Deployment Guide](DEPLOYMENT.md).

**Q: Page styles broken?**
Confirm all 10 JS/CSS files in `static/lib/` and the fonts in `static/lib/fonts/` exist (see the [static-asset table in the README](../README.md#42-frontend-static-assets-staticlib)).

**Q: Database connection failed (MySQL)?**
- Confirm MySQL service is running
- Confirm `BLOG_MYSQL_*` environment variables are correct
- Confirm `BLOG_DB_TYPE=mysql`
- Confirm database `microblog` exists

**Q: Database connection failed (SQLite)?**
- Confirm `BLOG_DB_TYPE=sqlite`
- Confirm `data/` directory exists and is writable
- Delete `data/microblog.db` and restart to reset the database

**Q: How to switch databases?**
Change `BLOG_DB_TYPE` environment variable (`mysql` or `sqlite`); code adapts automatically.

**Q: Forgot admin password / login says password is wrong?**
Passwords are stored as `generate_password_hash` hashes — **plaintext passwords cannot log in**. Note that `BLOG_INIT_ADMIN_PWD` only takes effect once when the admin table is empty (first initialization); it does **not** change the password of an existing admin. Options:

- **Option 1 (recommended, email recovery):** click "Forgot password" on the login page (`/admin/forgot`), submit your username and bound email, then open `/admin/reset/<token>` from the received email to set a new password (link valid for 30 minutes). Requires a bound email and working SMTP settings in `/admin/system_setting` (verify with "Send Test Mail" on that page).
- **Option 2 (fallback when no email is bound / SMTP is unavailable):** reset directly via a Python shell on the server:
```python
from werkzeug.security import generate_password_hash
from app.models import Admin
from app.extensions import db

# Execute within app context
admin = db.session.query(Admin).filter_by(username="admin").first()
admin.password = generate_password_hash("new-password")
db.session.commit()
```

For a brand-new deployment with an empty admin table, you can also visit `/admin/setup` in the browser and use the setup wizard.

**Q: Login fails behind nginx / keeps redirecting back to the login page?**
The most common cause: production mode sets `SESSION_COOKIE_SECURE=true` by default, and browsers never send a Secure cookie back over **plain HTTP**, so the session is lost. Check in order:
1. The bundled compose nginx serves HTTP (port 80) only — make sure `BLOG_COOKIE_SECURE=false` is set in `.env.docker` and recreate web; set it back to `true` after enabling HTTPS (443)
2. Make sure the proxy forwards the `Host` and `X-Forwarded-*` headers, and set `BLOG_PROXY_XFOR=1`, `BLOG_PROXY_XPROTO=1` (compose already provides these defaults)
3. In multi-worker / multi-instance deployments every process must share the same `BLOG_SECRET_KEY`, otherwise sessions cannot be verified across workers
The ready-made [nginx/nginx.conf](../nginx/nginx.conf) can be used as-is.

**Q: Requests return 400 with "Invalid Host header" / "Host 'xxx' is not trusted."?**
The app enforces a Host allowlist to prevent Host header injection. Add the hostname/domain you access it with (including port, e.g. `blog.example.com`) to the `BLOG_TRUSTED_HOSTS` environment variable (comma-separated) and restart; leave it empty to disable the check. The health-check path `/healthz` is exempt from the allowlist, so container probes are unaffected.

**Q: The web container stays unhealthy, or `/healthz` returns 503?**
`/healthz` runs `SELECT 1` against the database; a 503 means the app process is fine but the database is unreachable:
- Compose deployment: check `docker compose logs web` and `docker compose logs db`. During MySQL first-boot initialization the app retries every 3s for up to 90s; if it still fails after that, verify the `BLOG_MYSQL_*` credentials match the db container
- Direct MySQL deployment: confirm the database is running, the account has access to `microblog`, `BLOG_DB_TYPE=mysql` is set, and all required fields are present (the app refuses to start rather than silently falling back when fields are missing)

**Q: Permission denied when uploading images or writing SQLite in the container?**
On native Linux Docker, bind-mounted directories are owned by root by default, while the container runs as a non-root user. The image entrypoint [docker-entrypoint.sh](../docker-entrypoint.sh) automatically fixes ownership of `data/`, `uploads/banner`, `uploads/image`, and `backups/` at startup — rebuild with the latest image. If you customize the image, do not bypass this entrypoint.

**Q: What is the config file called, and what should I watch out for?**
- **Bare metal / local runs**: the app-side config file is `app.env` (template `app.env.example`, `cp app.env.example app.env`), loaded by python-dotenv at startup; it is listed in `.gitignore` and never committed
- **Backward compatibility**: the legacy `.env` is read only when `app.env` is absent, together with a migration warning (`mv .env app.env`); if both exist, `app.env` wins
- **Docker**: in-container variables are injected by `docker-compose.yml`, and the orchestration-side file is `.env.docker` (template `.env.docker.example`); neither `app.env` nor `.env` enters the image, so editing them has no effect on containers
- The file is read **once at process startup** — restart the service after editing (Docker: `docker compose --env-file .env.docker --profile full up -d`)
- Without python-dotenv installed the file is ignored; a startup warning tells you so

**Q: How to apply code changes?**
- Bare-metal: restart the service (`gunicorn` / `python run.py`)
- Docker: `docker compose build web && docker compose --env-file .env.docker --profile full up -d`
- Clear browser cache after template changes

**Q: After an upgrade the site only shows "Site under maintenance" (HTTP 503) and neither the site nor the admin area loads?**
That is the maintenance gate of **manual migration mode**: `BLOG_AUTO_MIGRATE=false` and the app detected that the database schema lags behind the code. Work through it in order:
1. **Back up first** — this must happen before migrating: use the admin "Database Backup" page or run `mysqldump` on the server
2. Log in at `/admin/login` — the login page is exempt from maintenance mode (the "Admin login" button on the upgrade page points there)
3. Open **"Operations & Security" → "Migrate Database"** in the admin sidebar, check the current DB version / target version / pending migrations and click "Run migration"; you can also run `flask init-db` on the server (idempotent)
4. Maintenance mode **clears itself** once the migration finishes — no restart needed (just refresh). If it still returns 503, read the service log: a `database migration failed` entry means the migration did not complete — fix the cause shown in the traceback (privileges, disk, connectivity) and retry

To go back to "migrate automatically on startup": set `BLOG_AUTO_MIGRATE` back to `true` (or remove the line) and restart. Note that when the database version is **higher** than the program version (code rolled back) **startup is refused by default** (the downgrade guard, see the next question); the database is never downgraded automatically. See [Deployment Guide 2.8](DEPLOYMENT.md#28-upgrading-and-schema-migrations).

**Q: Startup fails and the log says a code downgrade was detected?**
That is the **downgrade guard** (fail-fast): when the database schema version is higher than the program version, startup is refused by default — older code lacks the migration knowledge for the newer schema, and running it against that schema risks corrupting data. Two ways out:
- **Proper rollback (recommended)**: restore the pre-upgrade backup so the database matches the program version (the admin "Database Backup" page keeps automatic backups)
- **Controlled pass-through**: in a rolling-upgrade window (the new instance has already migrated, the old one has not been restarted yet) or a short rollback whose schema compatibility is confirmed, temporarily set `BLOG_ALLOW_SCHEMA_AHEAD=true` (warning only, no interception) — restore the "program version == database version" match as soon as possible afterwards

**Q: The site returns 503 with "Restore failed and rollback is incomplete"?**
That is **restore isolation** (since v1.4.1): a MySQL restore failed and the automatic rollback to the pre-restore snapshot also failed. A marker file keeps this state across process restarts. Only static files, `/healthz`, uploaded files, admin login/logout and the backup/restore entry points (`/admin/backup`, `/admin/backup/restore/<name>`) remain reachable. Sign in at `/admin/login`, run the restore again or restore the snapshot manually; the marker is cleared once a restore succeeds.

**Q: `docker compose` startup fails with a missing-variable / interpolation error?**
The current compose provides test defaults for the secret key and passwords, so after `cp .env.docker.example .env.docker` you **only need to set `MYSQL_ROOT_PASSWORD` and `MYSQL_PASSWORD`** to start (and SQLite mode `docker compose up -d web` doesn't even need that file). If errors persist, note:
- `docker compose` implicitly reads the root-level `.env`, but the app-side config file is now `app.env` and is **not read by compose**; only a leftover legacy `.env` (e.g. with `BLOG_DB_TYPE=mysql`) can affect SQLite mode — delete it or pass `--env-file` explicitly
- The health-based dependency conditions require Docker Compose **v2.20+**; upgrade older versions (the app-level 90s MySQL wait still works as a fallback)

**Q: `microblog-env-check-1` errors with `service "env-check" didn't complete successfully: exit 1`?**
That is the pre-start guard blocking startup (it passes silently when everything is fine). `up -d` prints only this one-line verdict and **not the guard's explanation**, so read the log first:

```bash
docker compose --profile full logs env-check
```

- `[ABORT] ... is still the template placeholder`: `.env.docker` was copied from the template but the passwords were never changed — replace both `please-change-to-strong-password` values (or the legacy `请替换为强密码`) with strong passwords (`openssl rand -base64 24`)
- `[ABORT] ... explicitly set to a public default password`: you literally set `MYSQL_ROOT_PASSWORD` / `MYSQL_PASSWORD` to the publicly documented test passwords — use strong ones instead
- `[ABORT] Missing MySQL/init.sql`: the host file is gone and the bind mount turned it into an empty directory — restore it from git
- Only `[SECURITY WARNING]` / `[SECURITY NOTE]` lines and no `[ABORT]`: nothing to fix. Without `.env.docker` the stack starts with the built-in test passwords of the `db` service, which is local-trial only — set `MYSQL_ROOT_PASSWORD` and `MYSQL_PASSWORD` before any public deployment (the session key needs no manual work: the web container generates one on first boot and persists it to `./data/.secret_key`)

**Q: First startup is slow?**
MySQL initial setup takes 30–60s. Orchestration waits for the `db` container to become `healthy` before starting `web`, and web also probes the database on startup (every 3s, up to 90s) before creating tables. This is expected. Watch progress with `docker compose logs -f db` and `docker compose logs -f web`.

**Q: gunicorn fails to start on Windows?**
gunicorn relies on Unix `fork` and doesn't support Windows. For local runs on Windows use waitress, which is already included in requirements.txt:
```powershell
waitress-serve --listen=127.0.0.1:5000 wsgi:application
```
On Linux / WSL2 / inside Docker keep using gunicorn: `gunicorn -w 4 -b 127.0.0.1:5000 "app:create_app()"`.

**Q: "Database backup/restore" fails with `returned non-zero exit status 2`?**
Exit code 2 means the mysql/mysqldump client rejected the command during **option parsing** (typically `unknown option '--xxx'`) — it **never even connected to the database**, so this is not a corrupt database or a data problem. ~~The classic cause is a client-version difference: `--skip-ssl` only exists in MariaDB / MySQL ≤8.0 clients, and **MySQL 8.4 clients have removed that spelling** (they only accept `--ssl-mode=DISABLED`), so both backup and restore can fail. The app is now **behaviour-driven**: it first runs with `--skip-ssl`, and if the client reports an unknown option it automatically retries with `--ssl-mode=DISABLED` (an unknown option fails during parsing, so nothing connects and nothing is written), finally dropping the flag to keep the client default; whichever spelling worked is cached. Note that **`--version` probing cannot be trusted**: `mysql --skip-ssl --version` prints the version and exits 0 (that client returns early on `--version` without validating the remaining options) while `mysqldump --skip-ssl --version` does report the error — the same flag is validated at different moments in the two clients.~~ TLS arguments come from `BLOG_MYSQL_TLS_MODE` (default `verify-identity`): the app tries `--ssl-mode=VERIFY_IDENTITY` then `--ssl-mode=VERIFY_CA` (adding `--ssl-ca` when `BLOG_MYSQL_SSL_CA` is set) and does **not** auto-downgrade when certificate verification fails. Unknown-option errors still fall back to the next candidate spelling, and the working combination is cached; `--skip-ssl` is only used when TLS is explicitly disabled with `BLOG_MYSQL_TLS_MODE=disabled` and `BLOG_MYSQL_TLS_ALLOW_DISABLED=true`. On failure the client's raw stderr is shown on the page instead of only an exit code. If the page shows a different message, act on that text:
- `Can't connect to MySQL server` / `Access denied`: wrong host, account, or `BLOG_MYSQL_*` values
- `Unknown database 'microblog'`: the target database does not exist — create it or switch to SQLite
- `[WinError 2]` / `command not found`: no client installed on the host — bare-metal runs need the MySQL/MariaDB client with its `bin` on `PATH` (container images bundle it, so they are unaffected)

**Q: After restoring a Windows backup into a Linux container the blog name reads "My Blog My Blog" (or images are broken)?**
A backup contains **only the database**, not the uploaded files under `uploads/` (`uploads/image/` holds the site logo, avatar, custom background and images embedded in articles; `uploads/banner/` holds carousel images). After a restore the URLs in the database still point at those files, but the files are not on the new machine, so the browser renders broken images; the navbar logo's `alt` happens to be the site name, so the broken image paints that alt text right next to the real site name — it looks as if the site name were stored twice. The app now checks whether the file exists before rendering: when the logo/avatar is missing it falls back to the built-in icon and placeholder avatar, so no broken images or duplicated text appear (the URL in the database is left untouched and display recovers as soon as the file is back). For a full migration, copy the uploads directory along with the backup file:

```bash
tar -czf uploads.tar.gz uploads                  # on the old machine (for Docker, run it in the bind-mounted dir)
tar -xzf uploads.tar.gz -C /path/to/MicroBlog    # on the new machine, into the project root
```
Re-uploading the logo, avatar and background from "Site Settings" / "About" also works; images inside article bodies must be re-inserted or copied as above.

**Q: Language switch not working?**
Confirm `.mo` compiled files exist in `translations/` (`translations/en/LC_MESSAGES/` and `translations/zh_Hans_CN/LC_MESSAGES/`). If `.po` files were modified, run `pybabel compile -d translations` to recompile. Source msgids are English; visitors without a language preference default to English, and the navbar toggle switches between English and Chinese via a POST to `/set_lang/<lang>` and saves the choice in the session.

**Q: Deploying to Vercel / serverless fails with `OSError: [Errno 30] Read-only file system: '/var/task/data'` (or repeated "cannot import wsgi.py")?**
On serverless platforms (Vercel / AWS Lambda) the function's code directory is read-only (Vercel: `/var/task`) and only `/tmp` is writable, so SQLite cannot create the default `data/microblog.db`. The app now raises a configuration error with fix instructions instead of crashing with a bare `OSError`. Pick one:
- **Recommended for production**: use an external MySQL — set `BLOG_DB_TYPE=mysql` plus `BLOG_MYSQL_HOST` / `BLOG_MYSQL_USER` / `BLOG_MYSQL_PWD` / `BLOG_MYSQL_DB` (configure them under Settings → Environment Variables in Vercel; the database must be reachable from Vercel outbound)
- **Demo only**: set `BLOG_SQLITE_PATH=/tmp/microblog.db` (`/tmp` is not persistent — data is lost when instances restart or scale down, and instances do not share it; never use this for a real site)

On Vercel you must also set `BLOG_ENV=production`, `BLOG_SECRET_KEY` (otherwise the app refuses to start) and `BLOG_TRUSTED_HOSTS=<your domain>` (otherwise requests return 400). Note that `uploads/` is not writable on Vercel (uploads fail) and the admin backup/restore feature is unusable. See [Deployment Guide 2.7](DEPLOYMENT.md#27-deploying-to-vercel-serverless-demo-only).

---

Related: [README](../README.md) · [Deployment Guide](DEPLOYMENT.md) · [Project Architecture](ARCHITECTURE.md)
