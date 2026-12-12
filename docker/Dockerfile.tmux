# TUI-mode variant: same toolchain as the base image, plus tmux and an
# entrypoint that runs agents as interactive claude sessions in tmux windows
# (driver feeds missions + nudges; sessions stay alive for back-and-forth).
#
# Build:  docker build -f docker/Dockerfile.tmux -t sapper-agent:tmux .
#         (requires sapper-agent:latest to exist locally)
FROM sapper-agent:latest

USER root
# Re-pin the apt mirror for this layer (it also repairs older base layers that
# still carry the stock /etc/apt/sources.list.d/kali.sources next to a dead
# mirror). apt-net.sh probes the candidates, and the cache mounts let a retry
# resume instead of re-downloading tmux and its libs.
ARG APT_MIRROR=auto
ARG SAPPER_APT_DIRECT=0
COPY docker/apt-net.sh /usr/local/bin/apt-net.sh
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    sh /usr/local/bin/apt-net.sh "$APT_MIRROR" \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get update \
    && apt-get install -y --no-install-recommends tmux \
    && apt-get clean

COPY docker/tmux-drive.sh      /opt/sapper/docker/tmux-drive.sh
COPY docker/entrypoint-tmux.sh /usr/local/bin/sapper-entrypoint
RUN chmod +x /usr/local/bin/sapper-entrypoint /opt/sapper/docker/tmux-drive.sh
USER agent
