# Alpha Deck backend — FastAPI on the pinned Python floor (matches CI + requires-python >=3.11).
FROM python:3.11-slim

WORKDIR /app

# tzdata: the daily-cron sidecar (the docker-compose `cron` SERVICE — ON by default; no `profiles:` exist)
# schedules at an EXPLICIT timezone (US market close, America/New_York) — the slim base ships no zoneinfo,
# so without this an explicit TZ would silently fall back to UTC and the job would fire at the wrong hour.
# The API service ignores it.
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*

# pg_dump for the operator DB-snapshot button (Slice 4). Debian's default postgresql-client LAGS the
# server (bookworm=15) and pg_dump REFUSES a newer server (16), so pin the MATCHING major from PGDG.
# The repo codename is derived from the base image ($VERSION_CODENAME) so a base bump doesn't break it.
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
      -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] \
https://apt.postgresql.org/pub/repos/apt $(. /etc/os-release && echo $VERSION_CODENAME)-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update && apt-get install -y --no-install-recommends postgresql-client-16 \
 && rm -rf /var/lib/apt/lists/*

# Editable install so the source tree at /app is what runs: the migrations (db/migrations/*.sql) and
# the demo seed samples (seed_data/) are read from the filesystem relative to the package, not
# packaged into site-packages. psycopg[binary] bundles its own libpq, so no system deps are needed.
COPY . .
# PIP_EXTRAS selects the optional-dependency extras baked into the image. It defaults to EMPTY, so the
# prod + dev API (backend) builds install exactly `pip install -e .` (the lean image — UNCHANGED). The prod
# CRON image passes PIP_EXTRAS=replay (docker-compose.yml, editions S5: the Scoreboard editions' nightly page
# job runs the replay engine after the nightly pass), and fork stacks pass `--build-arg PIP_EXTRAS=replay`
# (docker-compose.fork.yml; the Signals-Lab sig branch pioneered this) so the in-container backtest harness
# gets the `.[replay]` extra (duckdb + pyarrow) the lean image deliberately omits. Empty extras can't be
# written `".[]"` (pip rejects it), so branch on set.
ARG PIP_EXTRAS=""
RUN if [ -n "$PIP_EXTRAS" ]; then \
      pip install --no-cache-dir -e ".[$PIP_EXTRAS]"; \
    else \
      pip install --no-cache-dir -e .; \
    fi

# GIT_SHA — the commit this image was built from, stamped on every `calls` row the container writes
# (F1 / migration 0044: `code_sha`, so the record can tell "the facts changed" from "the code changed").
# Passed by docker-compose as `build.args.GIT_SHA: ${GIT_SHA:-}`; `scripts/deploy.sh` and the `deploy` skill
# prefix every rebuild with `GIT_SHA=$(git rev-parse HEAD)`.
#
# It sits AFTER the pip layer deliberately: a new sha on every deploy would otherwise bust the dependency
# cache and turn a 20-second rebuild into a full reinstall.
#
# Default EMPTY, and empty means UNKNOWN, never a value: `Settings.image_sha` maps a blank string to None so
# a rebuild that forgot the build arg stamps NULL rather than "". On bind-mounted tiers (dev/sig/fork mount
# ./backend over /app) this is the IMAGE's sha and can lag the running code — hence the honest field name.
ARG GIT_SHA=""
ENV ALPHADECK_IMAGE_SHA=$GIT_SHA

# O3 (2026-10-16) — unbuffered stdout/stderr, so every line a process prints reaches `docker logs` when it
# is printed. MEASURED without it: the cron's pipeline.daily output (stdout to a pipe = block-buffered)
# arrived in 60-75-line bursts ~12 min late, and the buffered tail was LOST when the 10-12 run was killed
# mid-way. The backend gets it too: the same loss on a crash, and a few extra writes cost nothing at this
# log volume. Placed down here so adding it left the cached apt + pip layers above valid.
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

# Security hardening PR 2 (docs/OPERATIONS.md §Connections) — the cap on IN-FLIGHT requests. Every request holds one
# database connection while it runs (there is no pool), so this bound, plus the background-job caps
# (ALPHADECK_DRAFT_JOBS_MAX_RUNNING / ALPHADECK_INGEST_JOBS_MAX_RUNNING), keeps the API's connections below
# Postgres's limit: past it uvicorn answers 503 at once instead of opening one more connection. A build arg for the
# image's default; the env var overrides it at run time.
ARG UVICORN_LIMIT_CONCURRENCY=64
ENV ALPHADECK_UVICORN_LIMIT_CONCURRENCY=$UVICORN_LIMIT_CONCURRENCY

# Wait for Postgres (db.wait: at most 300 s; after a VM restart every container starts at once and Postgres
# needs ~30 s) -> apply migrations (idempotent) -> seed the HIMS demo (idempotent) -> serve. `exec` hands signals
# (docker compose down / Ctrl-C) straight to uvicorn for a clean shutdown.
# `--workers 1` is DELIBERATE, not a default: the in-process member-load + research registries
# (workbench/ingest_jobs, workbench/research_runner) are per-process — >1 worker silently breaks the 409
# in-flight guard and job polls. The app lifespan also refuses env-driven scaling (assert_single_worker);
# do NOT raise this without building the DB-backed job store first.
# `--limit-concurrency` bounds in-flight requests (see ALPHADECK_UVICORN_LIMIT_CONCURRENCY above).
CMD ["sh", "-c", "python -m db.wait && python -m db.migrate && python -m pipeline.seed && exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1 --limit-concurrency ${ALPHADECK_UVICORN_LIMIT_CONCURRENCY:-64}"]
