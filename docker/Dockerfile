# sapper agent image for TSecBench hosted mode ( Throne Protocol qualifier ).
#
# Match rules (2026-10-17/18 online round):
#   - ONE submission attempt, 8h task limit, 50 challenges / 100 flags
#   - ranked by score, then elapsed time, then TOKEN USAGE
#   - no hints; model rate-limits are NOT grounds for a retry
#   - logs/trace are NOT viewable -> the image must fail loud, never hang
#
# Build:  docker build -f docker/Dockerfile -t sapper-agent:latest .
#         (or the wrapper: docker/build-all.sh | docker/build-all.ps1)
# Export: bash docker/build.sh          ->  dist/sapper-agent.tar.gz
#
# APT notes (read before touching the install layers):
#   * the mirror is resolved at build time by docker/apt-net.sh - it probes
#     aliyun/ustc/tuna/kali.download and takes the first one that answers.
#     Hard-coding a mirror is what broke the 2026-12-12 build: TUNA returned
#     403 to this network after ~26 minutes of downloads.
#   * every apt RUN carries BuildKit cache mounts for /var/cache/apt and
#     /var/lib/apt/lists, so a dropped connection resumes from the downloaded
#     .deb files instead of starting the toolchain over.
#   * the install is split in three groups: a failure in the slow offensive
#     group does not throw away the interpreter/base-tool group below it.
ARG KALI_IMAGE=kalilinux/kali-rolling:latest
FROM ${KALI_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive \
    PATH="/home/agent/.local/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    SAPPER_MODEL=glm-5.3-flash[1m] \
    SAPPER_TOTAL_MINUTES=470 \
    SAPPER_MINUTES_PER_CHALLENGE=9 \
    SAPPER_MAX_STEPS=10 \
    SAPPER_RETRY_MODEL=3 \
    SAPPER_ROOT=/work/runs

# --- apt transport: reachable mirror + retries + doc-free unpacking ---------
ARG APT_MIRROR=auto
ARG SAPPER_APT_DIRECT=0
COPY docker/apt-net.sh /usr/local/bin/apt-net.sh
RUN sh /usr/local/bin/apt-net.sh "$APT_MIRROR"

# --- offensive tooling (kali repo, curated to stay < 3GB) -------------------
# group 1/3 - shell, interpreters, build plumbing
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    rm -rf /var/lib/apt/lists/* \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl wget git jq unzip zip file xxd less vim \
        procps psmisc lsof tcpdump iproute2 iputils-ping net-tools \
        python3 python3-pip \
        nodejs npm \
        netcat-traditional socat \
        dnsutils whois \
        openssl \
        sudo

# group 2/3 - the big one: scanners, web fuzzers, crypto/pwn, db clients, AD
# (this is where the network usually dies, hence its own layer + cache mounts)
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    apt-get update \
    && apt-get install -y --no-install-recommends \
        nmap masscan \
        whatweb wafw00f nikto \
        gobuster ffuf dirb wfuzz \
        sqlmap \
        hydra \
        binwalk steghide exiftool \
        libgmp-dev libmpfr-dev libmpc-dev \
        redis-tools default-mysql-client postgresql-client \
        gdb checksec \
        smbclient smbmap \
        ldap-utils \
        enum4linux \
        responder impacket-scripts \
        proxychains4

# group 3/3 - wordlists + the only trimming that still saves space
# (files deleted in a later layer stay in the lower layer; see apt-net.sh)
#
# seclists is a SINGLE 559 MB .deb. apt cannot resume a partial download, so on
# a ~300 KB/s link every failed attempt paid the full price again. fetch-resume.py
# pulls it in parallel chunks into the apt cache mount (which survives failed
# builds) and keeps a .state file: an interrupted attempt continues where it
# stopped instead of restarting. Verified: identical sha256 to a plain fetch.
# The local file is installed with dpkg: "apt-get install ./file.deb" still tries
# the repo URI first, which on a slow link costs minutes of Ign/retry before it
# gives up and uses the file that is already on disk.
COPY docker/fetch-resume.py /usr/local/bin/fetch-resume.py
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    rm -rf /var/lib/apt/lists/* \
    && apt-get update \
    && LINE=$(apt-get install --print-uris -y --no-install-recommends seclists \
             | grep -E "seclists.*\.deb" | head -1) \
    && URL=$(printf '%s' "$LINE" | sed -n "s/^'\([^']*\)'.*/\1/p") \
    && SHA=$(apt-cache show seclists | sed -n 's/^SHA256: *//p' | head -1) \
    && echo "apt-net: seclists -> ${URL:-<already installed>} ${SHA:+sha256=$SHA}" \
    && if [ -n "$URL" ]; then \
         python3 /usr/local/bin/fetch-resume.py "$URL" \
                 /var/cache/apt/sapper/seclists.deb \
                 --connections 8 --sha256 "$SHA" \
         && dpkg -i /var/cache/apt/sapper/seclists.deb; \
       else \
         apt-get install -y --no-install-recommends seclists; \
       fi \
    && du -sh /usr/share/seclists \
    && rm -rf /usr/share/seclists/IOCs \
              /usr/share/seclists/Misc /usr/share/seclists/Username_Lists \
              /usr/share/seclists/Discovery/DNS \
    && du -sh /usr/share/seclists \
    && apt-get clean

# nuclei and BaiduPCS-Go (Go releases) — host-downloaded, checksum-verified
# archives. BaiduPCS-Go handles pan.baidu.com share transfer + extraction-code
# verification + download without adding a Python package dependency.
COPY docker/nuclei.zip /tmp/nuclei.zip
COPY docker/baidupcs-go.zip /tmp/baidupcs-go.zip
RUN echo 'b5f51388b510433668ca22fa5a1cb8840fb4d9725c5edc830554645010a62339  /tmp/baidupcs-go.zip' | sha256sum -c - \
    && unzip -o /tmp/nuclei.zip -d /usr/local/bin nuclei \
    && unzip -j -o /tmp/baidupcs-go.zip '*/BaiduPCS-Go' -d /usr/local/bin \
    && chmod +x /usr/local/bin/nuclei /usr/local/bin/BaiduPCS-Go \
    && BaiduPCS-Go --version \
    && rm -f /tmp/nuclei.zip /tmp/baidupcs-go.zip

# --- model CLI --------------------------------------------------------------
# --allow-scripts: kali's npm blocks postinstall by default, but claude-code
# ships a native binary that its postinstall (node install.cjs) must fetch.
# registry.npmjs.org resets connections on this network often enough to kill the
# build (ECONNRESET, 2026-12-12): retry with backoff, then fall back to the
# domestic mirror before giving up.
RUN npm install -g --allow-scripts=@anthropic-ai/claude-code @anthropic-ai/claude-code \
        --fetch-retries 5 --fetch-retry-maxtimeout 120000 --fetch-timeout 300000 \
    || npm install -g --allow-scripts=@anthropic-ai/claude-code @anthropic-ai/claude-code \
        --registry https://registry.npmmirror.com \
        --fetch-retries 5 --fetch-retry-maxtimeout 120000 --fetch-timeout 300000 \
    && claude --version \
    && npm cache clean --force

# --- python extras ----------------------------------------------------------
RUN pip3 install --no-cache-dir --break-system-packages \
        requests pyjwt "unicorn==2.0.1.post1" pwntools \
        pycryptodome sympy ROPgadget
# ropper is NOT installed: its dependency filebytes 0.10.2 cannot build on
# Python >= 3.12 (ast.Str removed) and kali-rolling now ships 3.14.
# ROPgadget covers the gadget-search use case.
# heavy/compiled extras: failure here must not kill the build (kb mentions them
# as optional; stdlib+sympy covers most crypto)
RUN pip3 install --no-cache-dir --break-system-packages gmpy2 z3-solver \
        || echo "WARN: gmpy2/z3 unavailable — continuing without them"

# --- sapper -----------------------------------------------------------------
COPY lib/        /opt/sapper/lib/
COPY templates/  /opt/sapper/templates/
COPY kb/         /opt/sapper/kb/
COPY README.md LICENSE SKILL.md /opt/sapper/

# --- non-root agent user ----------------------------------------------------
# Claude Code refuses --dangerously-skip-permissions as root; run unprivileged
# with a writable HOME for the model CLI's state.
RUN useradd -m -s /bin/bash agent \
    && mkdir -p /home/agent/.local/bin /work/runs \
    && ln -sf /opt/sapper/lib/sapper.py /home/agent/.local/bin/sapper \
    && chmod +x /opt/sapper/lib/sapper.py \
    && chown -R agent:agent /work /opt/sapper /home/agent

COPY docker/entrypoint.sh /usr/local/bin/sapper-entrypoint
RUN chmod +x /usr/local/bin/sapper-entrypoint

USER agent
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/sapper-entrypoint"]
