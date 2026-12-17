#!/usr/bin/env bash
# run-ctfd.sh - start the sapper legion against a CTFd-style platform (cookie auth).
#
# Required environment variables:
#   CTF_COOKIE             the Cookie header of a logged-in browser session, e.g. 'session=...'
#   ANTHROPIC_AUTH_TOKEN   the API key of your model gateway
#
# Optional environment variables (defaults shown):
#   CTF_BASE_URL=https://ctf.show        platform base URL
#   ANTHROPIC_BASE_URL=http://host.docker.internal:7863
#                                        model gateway. The URL is used INSIDE the container:
#                                        a gateway running on your own machine must be addressed
#                                        as host.docker.internal, never as 127.0.0.1
#   SAPPER_MODEL=                         model id, e.g. 'glm-5.3[1m]' or 'cn:deepseek-v4-flash'
#   SAPPER_TOTAL_MINUTES=470              total time budget in minutes
#   SAPPER_MAX_WORKERS=8                  max concurrent AI worker panes
#   DATA_DIR=                             host directory mapped to /work/runs (keeps graphs and
#                                        logs after the container is removed)
#   NAME=sapper                           container name
#   IMAGE=sapper:latest                   image to run
#
#   bash docker/run-ctfd.sh
#   CTF_COOKIE='session=...' ANTHROPIC_AUTH_TOKEN='sk-...' DATA_DIR=/path/to/data bash docker/run-ctfd.sh
set -euo pipefail

: "${CTF_COOKIE:?set CTF_COOKIE, e.g. CTF_COOKIE='session=...'}"
: "${ANTHROPIC_AUTH_TOKEN:?set ANTHROPIC_AUTH_TOKEN (your model gateway key)}"

CTF_BASE_URL="${CTF_BASE_URL:-https://ctf.show}"
ANTHROPIC_BASE_URL="${ANTHROPIC_BASE_URL:-http://host.docker.internal:7863}"
SAPPER_TOTAL_MINUTES="${SAPPER_TOTAL_MINUTES:-470}"
SAPPER_MAX_WORKERS="${SAPPER_MAX_WORKERS:-8}"
NAME="${NAME:-sapper}"
IMAGE="${IMAGE:-sapper:latest}"

if ! docker info >/dev/null 2>&1; then
  echo "run-ctfd: Docker is not running (start Docker Desktop first)" >&2
  exit 1
fi
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "run-ctfd: image $IMAGE not found - build it first: bash docker/build-all.sh" >&2
  exit 1
fi

# Docker reserves the name atomically. Never remove an existing container.

# Git Bash rewrites arguments that look like paths; keep the volume spec verbatim.
export MSYS_NO_PATHCONV=1
args=(run -d --name "$NAME")
if [[ -n "${DATA_DIR:-}" ]]; then
  mkdir -p -- "$DATA_DIR"
  [[ -d "$DATA_DIR" && -w "$DATA_DIR" ]] || { echo "Data directory is not writable" >&2; exit 1; }
  args+=(-v "${DATA_DIR}:/work/runs")
fi
args+=(
  -e SAPPER_PLATFORM=ctfd
  -e "CTF_BASE_URL=$CTF_BASE_URL"
  -e CTF_COOKIE
  -e "ANTHROPIC_BASE_URL=$ANTHROPIC_BASE_URL"
  -e ANTHROPIC_AUTH_TOKEN
  -e "SAPPER_TOTAL_MINUTES=$SAPPER_TOTAL_MINUTES"
  -e "SAPPER_MAX_WORKERS=$SAPPER_MAX_WORKERS"
)
[[ -n "${SAPPER_MODEL:-}" ]] && args+=(-e "SAPPER_MODEL=$SAPPER_MODEL")

docker "${args[@]}" "$IMAGE"

cat <<NOTE
==> started container '$NAME'
    platform = $CTF_BASE_URL   gateway = $ANTHROPIC_BASE_URL   budget = ${SAPPER_TOTAL_MINUTES}m
    follow the logs : docker logs -f $NAME
    watch the panes : docker exec -it $NAME tmux attach -t sapper-cmd   (detach: Ctrl-b d)
    war board       : docker exec -it $NAME /opt/sapper/docker/commander/worker.sh board
    stop            : docker stop $NAME        (data kept; docker start $NAME resumes)
    remove          : docker rm -f $NAME      (data lost unless DATA_DIR was set)
NOTE
