#!/usr/bin/env bash
# Deploy dispo-assistent on the VPS (WP 1.9; ARCHITECTURE 3.2, 19; SECURITY 4.1, 4.5).
#
# Usage: ops/deploy.sh <test|prod> [branch]        (branch defaults to main)
#
# Runs inside the checkout of one environment: one directory, one Compose project
# (dispo-assistent-<env>), one database, one bot and one .env per environment. Steps:
#   1. check .env: present, mode 600, APP_ENV matches, no CHANGE_ME placeholders left;
#   2. pull the branch fast-forward only, with the read-only deploy key (docs/OPERATIONS.md);
#   3. build the image dispo-assistent:<commit>;
#   4. start the database and wait until it is healthy;
#   5. migrate: alembic upgrade head, then the bootstrap of start values and permissions;
#   6. restart the app and wait until /ready answers.
# A failed step stops the script. A failed migration leaves the running app untouched.
#
# Loads compose.yaml and ops/compose.server.yaml only, never compose.override.yaml: on the
# server the API is bound to 127.0.0.1 (for the SSH tunnel) and nothing else is published.
# The script prints no value from .env.

set -euo pipefail

usage() {
    echo "usage: $0 <test|prod> [branch]" >&2
    exit 2
}
fail() {
    echo "deploy: $*" >&2
    exit 1
}
log() {
    printf '%s deploy: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

[ $# -ge 1 ] && [ $# -le 2 ] || usage
ENVIRONMENT=$1
BRANCH=${2:-main}
case "$ENVIRONMENT" in
    test | prod) ;;
    *) usage ;;
esac
PROJECT="dispo-assistent-$ENVIRONMENT"
READY_TIMEOUT_SECONDS=${READY_TIMEOUT_SECONDS:-180}

cd "$(dirname "$0")/.."
[ -f compose.yaml ] && [ -f ops/compose.server.yaml ] || fail "not a dispo-assistent checkout: $(pwd)"

# --- 1. .env ---------------------------------------------------------------------------
[ -f .env ] || fail ".env missing: copy .env.example to .env and fill it in (docs/OPERATIONS.md)"
mode=$(stat -c '%a' .env)
[ "$mode" = 600 ] || fail ".env has mode $mode, expected 600: chmod 600 .env"
app_env=$(sed -n 's/^APP_ENV=//p' .env | tail -n 1)
[ "$app_env" = "$ENVIRONMENT" ] || fail "APP_ENV in .env is '$app_env', expected '$ENVIRONMENT'"
if grep -q 'CHANGE_ME' .env; then
    fail ".env still contains CHANGE_ME placeholders"
fi

# --- 2. code ---------------------------------------------------------------------------
[ -z "$(git status --porcelain --untracked-files=no)" ] ||
    fail "local changes in the checkout: the server only pulls, it never edits"
log "pulling $BRANCH"
git fetch --quiet --prune origin
git checkout --quiet "$BRANCH"
git merge --quiet --ff-only "origin/$BRANCH"
APP_VERSION=$(git rev-parse --short=12 HEAD)
export APP_VERSION

compose() {
    docker compose --project-name "$PROJECT" --env-file .env \
        --file compose.yaml --file ops/compose.server.yaml "$@"
}

# --- 3. image --------------------------------------------------------------------------
log "building dispo-assistent:$APP_VERSION"
compose build --quiet migrate app

# --- 4. database -----------------------------------------------------------------------
log "starting the database"
compose up --detach --wait db

# --- 5. migration ----------------------------------------------------------------------
log "migrating"
compose run --rm --no-deps migrate

# --- 6. app ----------------------------------------------------------------------------
log "restarting the app"
compose up --detach --no-deps app

ready='import sys, urllib.request
sys.exit(0 if urllib.request.urlopen("http://127.0.0.1:8000/ready", timeout=5).status == 200 else 1)'
deadline=$((SECONDS + READY_TIMEOUT_SECONDS))
until compose exec -T app python -c "$ready" >/dev/null 2>&1; do
    if [ "$SECONDS" -ge "$deadline" ]; then
        compose ps
        compose logs --tail 40 app
        fail "app not ready after ${READY_TIMEOUT_SECONDS}s"
    fi
    sleep 3
done
log "deployed dispo-assistent:$APP_VERSION to $PROJECT, /ready answers"
