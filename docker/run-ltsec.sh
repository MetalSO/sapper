#!/usr/bin/env bash
# run-ltsec.sh - start sapper against an LTSec theory or Jeopardy competition (X-Token auth).
#
# Required:
#   LTSEC_TOKEN            the browser request's X-Token value
#   LTSEC_MATCH_URL        the competition page link; its UUID is the match hash
#                          (alternatively LTSEC_MATCH_HASH: the bare UUID, wins if set)
#   ANTHROPIC_AUTH_TOKEN   your model gateway key
# Optional:
#   LTSEC_MODE=theory|jeopardy (default theory)
#   LTSEC_BASE_URL=https://jdxab.ltsec.com
#   LTSEC_COOKIE=          auxiliary Cookie header (optional; auth is X-Token)
#   ANTHROPIC_BASE_URL=http://host.docker.internal:7863
#   SAPPER_MODEL=          model for the commander and the default for workers
#                          (default: the image default glm-5.3[1m])
#   SAPPER_MODEL_FLASH=    watchdog fallback model only (default glm-5.3-flash[1m])
#   DATA_DIR=              host directory mapped to /work/runs
#   NAME=sapper            container name
#   IMAGE=sapper:latest    image to run
set -euo pipefail

: "${LTSEC_TOKEN:?set LTSEC_TOKEN to the X-Token value}"
if [[ -z "${LTSEC_MATCH_HASH:-}" && -z "${LTSEC_MATCH_URL:-}" ]]; then
  echo "run-ltsec: set LTSEC_MATCH_URL (the competition page link) or LTSEC_MATCH_HASH (the match UUID)" >&2
  exit 1
fi
if [[ -z "${LTSEC_MATCH_HASH:-}" ]]; then
  LTSEC_MATCH_HASH="$(printf '%s' "$LTSEC_MATCH_URL" | grep -Eo \
    '[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}' | head -n 1 || true)"
  if [[ -z "$LTSEC_MATCH_HASH" ]]; then
    echo "run-ltsec: no match UUID found in LTSEC_MATCH_URL; expected a link like https://jdxab.ltsec.com/#/jeopardy/task-<uuid>.event" >&2
    exit 1
  fi
  export LTSEC_MATCH_HASH
fi
: "${ANTHROPIC_AUTH_TOKEN:?set ANTHROPIC_AUTH_TOKEN (your model gateway key)}"

LTSEC_BASE_URL="${LTSEC_BASE_URL:-https://jdxab.ltsec.com}"
LTSEC_MODE="${LTSEC_MODE:-theory}"
if [[ "$LTSEC_MODE" != "theory" && "$LTSEC_MODE" != "jeopardy" ]]; then
  echo "run-ltsec: LTSEC_MODE must be theory or jeopardy" >&2
  exit 1
fi
if [[ "$LTSEC_MODE" == "jeopardy" ]]; then
  PLATFORM=ltsec-jeopardy
else
  PLATFORM=ltsec
fi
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

# Docker reserves the name atomically. Never remove an existing container.
export MSYS_NO_PATHCONV=1
args=(run -d --name "$NAME")
if [[ -n "${DATA_DIR:-}" ]]; then
  mkdir -p -- "$DATA_DIR"
  [[ -d "$DATA_DIR" && -w "$DATA_DIR" ]] || { echo "Data directory is not writable" >&2; exit 1; }
  args+=(-v "${DATA_DIR}:/work/runs")
fi
args+=(
  -e "SAPPER_PLATFORM=$PLATFORM"
  -e "LTSEC_BASE_URL=$LTSEC_BASE_URL"
  -e LTSEC_TOKEN
  -e "LTSEC_MATCH_HASH=$LTSEC_MATCH_HASH"
  -e "ANTHROPIC_BASE_URL=$ANTHROPIC_BASE_URL"
  -e ANTHROPIC_AUTH_TOKEN
  -e "SAPPER_TOTAL_MINUTES=$SAPPER_TOTAL_MINUTES"
  -e "SAPPER_MAX_WORKERS=$SAPPER_MAX_WORKERS"
)
[[ -n "${LTSEC_COOKIE:-}" ]] && args+=(-e LTSEC_COOKIE)
[[ -n "${SAPPER_MODEL:-}" ]] && args+=(-e "SAPPER_MODEL=$SAPPER_MODEL")
[[ -n "${SAPPER_MODEL_FLASH:-}" ]] && args+=(-e "SAPPER_MODEL_FLASH=$SAPPER_MODEL_FLASH")
for key in LTSEC_PATH_TASK LTSEC_PATH_COMMIT LTSEC_PATH_SUBMIT LTSEC_PATH_INFO \
           LTSEC_JEOPARDY_PATH_TASK LTSEC_JEOPARDY_PATH_DETAIL \
           LTSEC_JEOPARDY_PATH_CREATE LTSEC_JEOPARDY_PATH_DESTROY \
           LTSEC_JEOPARDY_PATH_DELAY LTSEC_JEOPARDY_PATH_INFO \
           LTSEC_JEOPARDY_PATH_ATTACHMENT LTSEC_JEOPARDY_PATH_SUBMIT \
           LTSEC_JEOPARDY_INSTANCE_WAIT_S SAPPER_ATTACHMENT_DOWNLOAD \
           SAPPER_PAN_DOWNLOADER SAPPER_PAN_DOWNLOAD_CMD SAPPER_PAN_TIMEOUT_S \
           SAPPER_PAN_DOWNLOAD_LIB \
           BAIDUPCS_COOKIES BAIDUPCS_CONFIG_HOME YOUGET_COOKIES YTDLP_COOKIES; do
  [[ -n "${!key:-}" ]] && args+=(-e "$key")
done

docker "${args[@]}" "$IMAGE"

cat <<NOTE
==> started container '$NAME'
    platform = $LTSEC_BASE_URL ($LTSEC_MODE)   match = $LTSEC_MATCH_HASH
    gateway = $ANTHROPIC_BASE_URL   budget = ${SAPPER_TOTAL_MINUTES}m
    model   = ${SAPPER_MODEL:-glm-5.3[1m] (image default)}
    follow the logs : docker logs -f $NAME
    watch the panes : docker exec -it $NAME tmux attach -t sapper-cmd   (detach: Ctrl-b d)
    stop            : docker stop $NAME        (data kept; docker start $NAME resumes)
NOTE
