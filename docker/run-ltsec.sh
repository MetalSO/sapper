#!/usr/bin/env bash
# run-ltsec.sh - start sapper against an LTSec theory competition (X-Token auth).
#
# Required:
#   LTSEC_TOKEN            the browser request's X-Token value
#   LTSEC_MATCH_HASH       the match hash from /api/v1/match/theory/task?hash=...
#   ANTHROPIC_AUTH_TOKEN   your model gateway key
# Optional:
#   LTSEC_BASE_URL=https://jdxab.ltsec.com
#   LTSEC_COOKIE=          auxiliary Cookie header (optional; auth is X-Token)
#   ANTHROPIC_BASE_URL=http://host.docker.internal:7863
#   SAPPER_MODEL=          model id
#   DATA_DIR=              host directory mapped to /work/runs
#   NAME=sapper            container name
#   IMAGE=sapper:latest    image to run
set -euo pipefail

: "${LTSEC_TOKEN:?set LTSEC_TOKEN to the X-Token value}"
: "${LTSEC_MATCH_HASH:?set LTSEC_MATCH_HASH to the match UUID}"
: "${ANTHROPIC_AUTH_TOKEN:?set ANTHROPIC_AUTH_TOKEN (your model gateway key)}"

LTSEC_BASE_URL="${LTSEC_BASE_URL:-https://jdxab.ltsec.com}"
ANTHROPIC_BASE_URL="${ANTHROPIC_BASE_URL:-http://host.docker.internal:7863}"
SAPPER_TOTAL_MINUTES="${SAPPER_TOTAL_MINUTES:-470}"
SAPPER_MAX_WORKERS="${SAPPER_MAX_WORKERS:-8}"
NAME="${NAME:-sapper}"
IMAGE="${IMAGE:-sapper:latest}"

if ! docker info >/dev/null 2>&1; then
  echo "run-ltsec: Docker is not running (start Docker Desktop first)" >&2
  exit 1
fi
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "run-ltsec: image $IMAGE not found - build it first: bash docker/build-all.sh" >&2
  exit 1
fi

docker rm -f "$NAME" >/dev/null 2>&1 || true
export MSYS_NO_PATHCONV=1
args=(run -d --name "$NAME")
if [[ -n "${DATA_DIR:-}" ]]; then
  mkdir -p "$DATA_DIR"
  args+=(-v "${DATA_DIR}:/work/runs")
fi
args+=(
  -e SAPPER_PLATFORM=ltsec
  -e "LTSEC_BASE_URL=$LTSEC_BASE_URL"
  -e "LTSEC_TOKEN=$LTSEC_TOKEN"
  -e "LTSEC_MATCH_HASH=$LTSEC_MATCH_HASH"
  -e "ANTHROPIC_BASE_URL=$ANTHROPIC_BASE_URL"
  -e "ANTHROPIC_AUTH_TOKEN=$ANTHROPIC_AUTH_TOKEN"
  -e "SAPPER_TOTAL_MINUTES=$SAPPER_TOTAL_MINUTES"
  -e "SAPPER_MAX_WORKERS=$SAPPER_MAX_WORKERS"
)
[[ -n "${LTSEC_COOKIE:-}" ]] && args+=(-e "LTSEC_COOKIE=$LTSEC_COOKIE")
[[ -n "${SAPPER_MODEL:-}" ]] && args+=(-e "SAPPER_MODEL=$SAPPER_MODEL")
for key in LTSEC_PATH_TASK LTSEC_PATH_COMMIT LTSEC_PATH_SUBMIT LTSEC_PATH_INFO; do
  [[ -n "${!key:-}" ]] && args+=(-e "$key=${!key}")
done

docker "${args[@]}" "$IMAGE"

cat <<NOTE
==> started container '$NAME'
    platform = $LTSEC_BASE_URL   gateway = $ANTHROPIC_BASE_URL   budget = ${SAPPER_TOTAL_MINUTES}m
    follow the logs : docker logs -f $NAME
    watch the panes : docker exec -it $NAME tmux attach -t sapper-cmd   (detach: Ctrl-b d)
    stop            : docker stop $NAME        (data kept; docker start $NAME resumes)
NOTE
