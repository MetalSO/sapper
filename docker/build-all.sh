#!/usr/bin/env bash
# build-all.sh - build the sapper images in dependency order.
#
#   bash docker/build-all.sh              # build the three layers
#   bash docker/build-all.sh --no-cache   # rebuild every layer from scratch
#
# Layer 1  docker/Dockerfile            -> sapper-agent:latest  (Kali + tools + sapper)
# Layer 2  docker/Dockerfile.tmux       -> sapper-agent:tmux    (+ tmux runtime)
# Layer 3  docker/Dockerfile.commander  -> sapper:latest        (+ commander, worker, watchdog)
#
# Only the last image (sapper:latest) is run; the first two are build cache layers.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

EXTRA=()
if [[ "${1:-}" == "--no-cache" ]]; then
  EXTRA=(--no-cache)
elif [[ -n "${1:-}" ]]; then
  echo "usage: bash docker/build-all.sh [--no-cache]" >&2
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "build-all: Docker is not running (start Docker Desktop first)" >&2
  exit 1
fi

build() {  # build <dockerfile> <tag>
  echo "==> building $2 from $1"
  docker build -f "$1" ${EXTRA[@]+"${EXTRA[@]}"} -t "$2" .
}

build docker/Dockerfile            sapper-agent:latest
build docker/Dockerfile.tmux       sapper-agent:tmux
build docker/Dockerfile.commander  sapper:latest

cat <<'NOTE'
==> done. Start it with:
      bash docker/run-ctfd.sh
    or see the "Quick Start" section of README.md for the full docker run command.
NOTE
