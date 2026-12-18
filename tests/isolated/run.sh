#!/usr/bin/env bash
# The CI's Python checks on any Docker host, against a throwaway PostgreSQL, without a second stack
# and without building an image: the working tree is mounted over an image that already has the
# dependencies and the built web client. Nothing here touches the formal instance's containers,
# network or database.
#
#   tests/isolated/run.sh [image]          default image: ssap_info-app (the running one's tag)
#
# Run it from the repository root. Docker needs sudo on some hosts; set DOCKER="sudo -n docker".
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
read -r -a DOCKER <<<"${DOCKER:-docker}"   # e.g. DOCKER="sudo -n docker"
IMAGE="${1:-ssap_info-app:latest}"
# Own names, apart from keep.sh's, so both can be used at the same time.
NET=ssap_isolated_run
DB=ssap-isolated-run-db
APP=ssap-isolated-run-app

cleanup() { "${DOCKER[@]}" rm -f "$APP" "$DB" >/dev/null 2>&1 || true; "${DOCKER[@]}" network rm "$NET" >/dev/null 2>&1 || true; }
trap cleanup EXIT
"${DOCKER[@]}" network create "$NET" >/dev/null
# The alias `db` keeps the Compose URLs of CI (postgresql://demo@db/demo) unchanged.
"${DOCKER[@]}" run -d --name "$DB" --network "$NET" --network-alias db \
    -e POSTGRES_DB=demo -e POSTGRES_USER=demo -e POSTGRES_PASSWORD=demo postgres:16-alpine >/dev/null
"${DOCKER[@]}" run -d --name "$APP" --network "$NET" -v "$SRC:/src" -w /src --entrypoint sleep "$IMAGE" infinity >/dev/null
# The client is built into the image at /app/static; the mounted tree has only its sources.
"${DOCKER[@]}" exec "$APP" ln -sfn /app/static /src/static
# -h: the entrypoint's first server listens on the unix socket only while it initialises the cluster.
until "${DOCKER[@]}" exec "$DB" pg_isready -h 127.0.0.1 -U demo >/dev/null 2>&1; do sleep 1; done

APP_PASSWORD="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' | cut -c1-48)"
"${DOCKER[@]}" exec -i "$APP" bash -c "cat > /tmp/test.env" <<ENV
DATABASE_URL=postgresql://ssap_app:${APP_PASSWORD}@db/demo
SSAP_MIGRATION_URL=postgresql://demo@db/demo
PGPASSWORD=demo
SSAP_APP_PASSWORD=${APP_PASSWORD}
SSAP_DB_SIGNING_KEY=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
SSAP_ADMIN_PASSWORD=$(head -c 18 /dev/urandom | base64 | tr -d '/+\n')
STUDENT_DEMO_PASSWORD=$(head -c 15 /dev/urandom | base64 | tr -d '/+\n')
TEACHER_DEMO_PASSWORD=$(head -c 15 /dev/urandom | base64 | tr -d '/+\n')
DEMO_ACCOUNTS_ENABLED=true
PYTHONPATH=/src
DIFY_INSIGHTS_TOKENS=ci-isolated-data-tool:信息学院
SSAP_TEST_DATA_TOKEN=ci-isolated-data-tool
DIFY_INGEST_TOKENS=ci-isolated-material-review:信息学院
SSAP_TEST_INGEST_TOKEN=ci-isolated-material-review
ENV

step() { printf '\n==== %s ====\n' "$1"; }
in_app() { "${DOCKER[@]}" exec "$APP" bash -c "set -a; . /tmp/test.env; set +a; $*"; }

step "migrate"
in_app "python -m campus_migrate"
step "render_dsl --check"
in_app "python dify/apps/render_dsl.py --check authorized-data staff-assistant student-qa conversation-title batch-review ingest-review table-schema wall-information wall-analysis profile-query question-router growth-portrait"
step "compileall"
in_app "python -m compileall -q *.py scripts tests/rls_live.py && echo compiled"
step "check_docs"
in_app "python scripts/check_docs.py"
step "RLS (tests/rls_live.py, its own database)"
set +e
in_app "SSAP_ISOLATED_TEST=yes SSAP_OWNER_NAME=demo python tests/rls_live.py" 2>&1 | tail -40
RLS=${PIPESTATUS[0]}
set -e
step "application (uvicorn inside the container, demo accounts)"
"${DOCKER[@]}" exec -d "$APP" bash -c "set -a; . /tmp/test.env; set +a; exec uvicorn demo:app --host 127.0.0.1 --port 8080 --no-access-log"
for _ in $(seq 1 60); do
    if "${DOCKER[@]}" exec "$APP" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health/ready', timeout=2)" >/dev/null 2>&1; then break; fi
    sleep 1
done
step "conversation titles + unit tests (tests/python, owner connection as in CI)"
set +e
in_app "DATABASE_URL=postgresql://demo@db/demo SSAP_TEST_ORIGIN=http://127.0.0.1:8080 python tests/check_conversation_titles.py && DATABASE_URL=postgresql://demo@db/demo SSAP_TEST_ORIGIN=http://127.0.0.1:8080 python -m unittest discover -s tests/python" 2>&1 | tail -60
UNIT=${PIPESTATUS[0]}
set -e
printf '\n==== summary: rls=%s unit=%s ====\n' "$RLS" "$UNIT"
[ "$RLS" = 0 ] && [ "$UNIT" = 0 ]
