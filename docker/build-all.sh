#!/usr/bin/env bash
# build-all.sh - build the sapper images in dependency order, layer by layer.
#
#   bash docker/build-all.sh                        # all three layers
#   bash docker/build-all.sh --layer base           # only the Kali toolchain layer
#   bash docker/build-all.sh --layer tmux,commander # layers 2+3 only
#   bash docker/build-all.sh --layer base --mirror aliyun --direct-apt
#   bash docker/build-all.sh --layer commander --no-cache
#
# Layer 1  docker/Dockerfile            -> sapper-agent:latest  (Kali + tools + sapper)
# Layer 2  docker/Dockerfile.tmux       -> sapper-agent:tmux    (+ tmux runtime)
# Layer 3  docker/Dockerfile.commander  -> sapper:latest        (+ commander, worker, watchdog)
#
# Only the last image (sapper:latest) is run; the first two are build cache layers.
#
# Each layer is retried on failure and logged to docker/build-logs/. apt downloads
# are cached by BuildKit, so a retry resumes instead of re-downloading the
# toolchain. The apt mirror is probed inside the image (docker/apt-net.sh);
# --mirror / --direct-apt only pin that choice.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

LAYERS="all"
MIRROR="auto"
DIRECT=0
RETRY=2
NOCACHE=0
VERIFY=0
LOGDIR="docker/build-logs"

usage() {
  cat >&2 <<'EOF'
usage: bash docker/build-all.sh [options]
  --layer all|base|tmux|commander[,..]  layers to build (default: all)
  --mirror auto|aliyun|ustc|tuna|kali   apt mirror to prefer (default: auto)
  --direct-apt                          bypass the Docker Desktop proxy for it
  --retry N                             attempts per layer (default: 2)
  --no-cache                            rebuild the selected layers from scratch
  --verify                              boot sapper:latest once and check the toolchain
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --layer)     LAYERS="${2:-}"; shift 2 ;;
    --layer=*)   LAYERS="${1#*=}"; shift ;;
    --mirror)    MIRROR="${2:-auto}"; shift 2 ;;
    --mirror=*)  MIRROR="${1#*=}"; shift ;;
    --direct-apt) DIRECT=1; shift ;;
    --retry)     RETRY="${2:-2}"; shift 2 ;;
    --retry=*)   RETRY="${1#*=}"; shift ;;
    --no-cache)  NOCACHE=1; shift ;;
    --verify)    VERIFY=1; shift ;;
    -h|--help)   usage; exit 0 ;;
    *) echo "build-all: unknown argument '$1'" >&2; usage; exit 1 ;;
  esac
done

layer_file()  { case "$1" in base) echo docker/Dockerfile ;; tmux) echo docker/Dockerfile.tmux ;; commander) echo docker/Dockerfile.commander ;; esac; }
layer_tag()   { case "$1" in base) echo sapper-agent:latest ;; tmux) echo sapper-agent:tmux ;; commander) echo sapper:latest ;; esac; }
layer_needs() { case "$1" in base) echo "" ;; tmux) echo sapper-agent:latest ;; commander) echo sapper-agent:tmux ;; esac; }

require_files() {
  local name="$1" f
  shift
  for f in "$@"; do
    [[ -e "$f" ]] || { echo "build-all: missing build input '$f' (needed by $name)" >&2; exit 1; }
  done
}

image_exists() { docker image inspect "$1" >/dev/null 2>&1; }

SELECTED=()
if [[ "$LAYERS" == "all" ]]; then
  SELECTED=(base tmux commander)
else
  IFS=',' read -r -a wanted <<< "$LAYERS"
  for name in base tmux commander; do
    for w in "${wanted[@]}"; do
      [[ "$w" == "$name" ]] && SELECTED+=("$name")
    done
  done
fi
[[ ${#SELECTED[@]} -gt 0 ]] || { echo "build-all: nothing selected (--layer all|base|tmux|commander)" >&2; exit 1; }

if ! docker info >/dev/null 2>&1; then
  echo "build-all: Docker is not running (start Docker Desktop first)" >&2
  exit 1
fi

for name in "${SELECTED[@]}"; do
  case "$name" in
    base) require_files base docker/Dockerfile docker/apt-net.sh docker/fetch-resume.py \
            docker/nuclei.zip docker/baidupcs-go.zip docker/entrypoint.sh \
            lib/sapper.py templates kb README.md LICENSE SKILL.md ;;
    tmux) require_files tmux docker/Dockerfile.tmux docker/apt-net.sh \
            docker/tmux-drive.sh docker/entrypoint-tmux.sh ;;
    commander) require_files commander docker/Dockerfile.commander docker/apt-net.sh \
            docker/commander/worker.sh docker/commander/watchdog.sh \
            docker/commander/entrypoint.sh docker/commander/codex-home/config.toml ;;
  esac
  need="$(layer_needs "$name")"
  if [[ -n "$need" ]] && ! image_exists "$need"; then
    echo "build-all: layer '$name' needs image $need, which does not exist yet" >&2
    echo "           build it first: --layer $name" >&2
    exit 1
  fi
done

mkdir -p "$LOGDIR"
STAMP="$(date +%Y%m%d-%H%M%S)"

echo "==> sapper image build"
echo "    layers  : ${SELECTED[*]}"
echo "    mirror  : $MIRROR$([[ $DIRECT == 1 ]] && echo ' (direct, no proxy)')"
echo "    retries : $RETRY per layer"
echo "    logs    : $LOGDIR"
echo

for name in "${SELECTED[@]}"; do
  file="$(layer_file "$name")"
  tag="$(layer_tag "$name")"
  log="$LOGDIR/$name-$STAMP.log"
  args=(build -f "$file" --progress=plain -t "$tag" --build-arg "APT_MIRROR=$MIRROR")
  [[ $DIRECT == 1 ]] && args+=(--build-arg SAPPER_APT_DIRECT=1)
  [[ $NOCACHE == 1 ]] && args+=(--no-cache)
  args+=(.)

  echo "==> [$name] building $tag from $file"
  attempt=0
  max=$(( RETRY + 1 ))
  code=1
  start=$SECONDS
  while (( attempt < max )); do
    attempt=$(( attempt + 1 ))
    if (( attempt > 1 )); then
      echo "==> [$name] retry $(( attempt - 1 ))/$RETRY (apt cache is warm: resumes, not restarts)"
      sleep 5
    fi
    set +e
    docker "${args[@]}" 2>&1 | tee -a "$log"
    code=${PIPESTATUS[0]}
    set -e
    (( code == 0 )) && break
  done

  if (( code != 0 )); then
    echo "==> [$name] FAILED after $attempt attempt(s), $(( SECONDS - start ))s, exit code $code" >&2
    echo "    log: $log" >&2
    tail -n 30 "$log" >&2 || true
    if grep -qE "Unable to connect|Failed to fetch|403  Forbidden|Temporary failure resolving" "$log"; then
      echo >&2
      echo "apt ran out of network. The .deb cache survives, so just resume:" >&2
      echo "    bash docker/build-all.sh --layer $name --mirror aliyun" >&2
      echo "  (or --mirror ustc | --layer kali | --direct-apt)" >&2
    fi
    echo >&2
    echo "Nothing above this layer was built. Resume with:" >&2
    echo "    bash docker/build-all.sh --layer $name" >&2
    exit "$code"
  fi
  echo "==> [$name] ok in $(( SECONDS - start ))s -> $tag"
  echo
done

if [[ $VERIFY == 1 ]]; then
  if image_exists sapper:latest; then
    echo "==> verify: booting sapper:latest once to check the toolchain"
    docker run --rm --entrypoint sh sapper:latest -lc \
      'set -e; nmap --version | head -1; tmux -V; python3 -c "import requests, pwn, Crypto; print(\"python-extras ok\")"; claude --version'
    echo "==> verify ok"
  else
    echo "==> verify skipped: sapper:latest not built in this run" >&2
  fi
  echo
fi

echo "==> images"
docker images --format '{{.Repository}}:{{.Tag}} {{.Size}} {{.CreatedSince}}' \
  | grep -E '^(sapper-agent:|sapper:latest)' || true

cat <<'NOTE'

==> done. Start it with:
      bash docker/run-ctfd.sh
      bash docker/run-ltsec.sh
    or see the "Quick Start" section of README.md for the full docker run command.
NOTE
