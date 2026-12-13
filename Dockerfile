# ============================================================
# Flask blog Docker image
# Base: python:3.11-slim (balances size and compatibility)
# Runtime: gunicorn 4 workers
# ============================================================
FROM python:3.11-slim

# Python runtime optimization; container keeps default UTC timezone
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install system dependencies (gcc for pymysql build; curl for health check;
# gosu for entrypoint privilege drop from root to appuser;
# default-mysql-client provides mysqldump/mysql for admin backup/restore;
# no host-side client installation needed)
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc \
        curl \
        gosu \
        tzdata \
        default-mysql-client \
    && rm -rf /var/lib/apt/lists/*

# Install dependencies first (leverages Docker layer cache)
COPY requirements.txt .
RUN pip install -r requirements.txt

# Copy project code
COPY . .

# Create runtime directories (data + uploads: banner/article/logo/avatar/bg + logs)
RUN mkdir -p data logs uploads/banner uploads/image

# Non-root runtime (entrypoint fixes mount ownership as root then gosu drops to appuser)
RUN useradd -r -u 1000 -g root appuser \
    && chown -R appuser:root /app

# Entrypoint: fix bind-mount permissions -> drop to appuser -> exec CMD
# sed strips \r for Windows CRLF compatibility
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
    && chmod +x /usr/local/bin/docker-entrypoint.sh
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

EXPOSE 5000

# Health check: /healthz validates process and database connectivity; exempt from Host whitelist.
# start-period 40s accommodates slow first-time MySQL container initialization.
# Dual-port fallback: gunicorn and uwsgi HTTP mode listen on 5000; after switching to uwsgi protocol mode
# port 5000 becomes uwsgi binary protocol; curl probes uwsgi.ini's always-on HTTP probe port 5001.
HEALTHCHECK --interval=15s --timeout=5s --start-period=40s --retries=5 \
    CMD curl -fsS http://127.0.0.1:5000/healthz || curl -fsS http://127.0.0.1:5001/healthz || exit 1

# Startup command (to switch to uWSGI: uncomment #uwsgi==2.0.31 in requirements.txt, add libc6-dev, then change to ["uwsgi", "--ini", "uwsgi.ini"]; see docs/DEPLOYMENT.md uWSGI section)
CMD ["gunicorn", \
     "-w", "4", \
     "-b", "0.0.0.0:5000", \
     "--timeout", "60", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "wsgi:application"]
