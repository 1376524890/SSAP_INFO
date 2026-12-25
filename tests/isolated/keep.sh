#!/usr/bin/env bash
# A kept-around instance of the isolated test environment of tests/isolated/run.sh, for iterating:
#   keep.sh up            (re)create network + db + app container from the working tree copy
#   keep.sh run 'cmd...'  run a shell command inside the app container with the test environment loaded
#   keep.sh down          remove the three
# The source tree on this host is ~/ssap-qa-work/record-intake-src (rsync from the development machine);
# nothing of the formal instance is touched. IMAGE selects the image that has the dependencies and the
# built web client.
set -euo pipefail
D=(sudo -n docker)
SRC="${RI_SRC:-$HOME/ssap-qa-work/record-intake-src}"
NET=ssap_isolated_test
DB=ssap-isolated-test-db
APP=ssap-isolated-test-app
IMAGE="${IMAGE:-ssap_info-app:pr55-f371681}"

up() {
  "${D[@]}" rm -f "$APP" "$DB" >/dev/null 2>&1 || true
  "${D[@]}" network inspect "$NET" >/dev/null 2>&1 || "${D[@]}" network create "$NET" >/dev/null
  "${D[@]}" run -d --name "$DB" --network "$NET" --network-alias db \
      -e POSTGRES_DB=demo -e POSTGRES_USER=demo -e POSTGRES_PASSWORD=demo postgres:16-alpine >/dev/null
  "${D[@]}" run -d --name "$APP" --network "$NET" -v "$SRC:/src" -w /src --entrypoint sleep "$IMAGE" infinity >/dev/null
  # The client is built into the image at /app/static. A `static` directory of the mounted tree (a fresh
  # build copied there) takes the place of the image's.
  "${D[@]}" exec "$APP" sh -c '[ -e /src/static ] || ln -s /app/static /src/static'
  until "${D[@]}" exec "$DB" pg_isready -h 127.0.0.1 -U demo >/dev/null 2>&1; do sleep 1; done
  hex() { head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; }
  APP_PASSWORD="$(hex 24 | cut -c1-48)"
  "${D[@]}" exec -i "$APP" bash -c "cat > /tmp/test.env" <<ENV
DATABASE_URL=postgresql://ssap_app:${APP_PASSWORD}@db/demo
SSAP_MIGRATION_URL=postgresql://demo@db/demo
PGPASSWORD=demo
SSAP_APP_PASSWORD=${APP_PASSWORD}
SSAP_DB_SIGNING_KEY=$(hex 32)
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
  "${D[@]}" exec "$APP" bash -c 'set -a; . /tmp/test.env; set +a; python -m campus.migrate'
  echo "ready: ${APP} (db ${DB})"
}
case "${1:-}" in
  up) up ;;
  down) "${D[@]}" rm -f "$APP" "$DB" >/dev/null 2>&1 || true; "${D[@]}" network rm "$NET" >/dev/null 2>&1 || true; echo removed ;;
  run) shift; exec "${D[@]}" exec -i "$APP" bash -c "set -a; . /tmp/test.env; set +a; $*" ;;
  *) sed -n '2,7p' "$0"; exit 2 ;;
esac
