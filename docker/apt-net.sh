#!/bin/sh
# apt-net.sh - point kali's apt at a mirror that actually answers, once per layer.
#
#   sh /usr/local/bin/apt-net.sh "${APT_MIRROR:-auto}"
#
# Why this file exists (build failure of 2026-12-12):
#   * kali-rolling ships /etc/apt/sources.list.d/kali.sources -> http.kali.org,
#     which 502s behind the build proxy. It has to be removed, otherwise a
#     single dead source fails the whole `apt-get update`.
#   * the mirror that used to be hard-coded - mirrors.tuna.tsinghua.edu.cn -
#     now answers "403 Forbidden" to this network for every path, so a fixed
#     source bricks the build AFTER ~26 minutes of downloads:
#         E: Failed to fetch ... Unable to connect to mirrors.tuna.tsinghua.edu.cn
#     Probing the candidates instead keeps the build alive when one mirror dies.
#
# Build args (see docker/build-all.ps1 -Mirror / -DirectApt):
#   APT_MIRROR        auto (default) | aliyun | ustc | tuna | kali | <base url>
#   SAPPER_APT_DIRECT 1 = bypass the Docker Desktop proxy for the chosen mirror.
#                     Domestic mirrors crawl through that proxy, so "direct" is
#                     usually 5-10x faster there.
#
# Exit code 1 = no candidate served kali-rolling; nothing is written in that case.
set -eu

REQUESTED="${1:-auto}"

case "$REQUESTED" in
  auto)   CANDIDATES="http://mirrors.aliyun.com http://mirrors.ustc.edu.cn http://mirrors.tuna.tsinghua.edu.cn http://kali.download" ;;
  aliyun) CANDIDATES="http://mirrors.aliyun.com" ;;
  ustc)   CANDIDATES="http://mirrors.ustc.edu.cn" ;;
  tuna)   CANDIDATES="http://mirrors.tuna.tsinghua.edu.cn" ;;
  kali)   CANDIDATES="http://kali.download" ;;
  *)      CANDIDATES="$REQUESTED" ;;
esac

# Transport policy used by BOTH the probe and the real apt run, so a mirror that
# probes fine cannot then fail because apt picked a different address family.
PROBE_CONF=/etc/apt/apt.conf.d/79-sapper-probe
{
  echo 'Acquire::ForceIPv4 "true";'
  echo 'Acquire::http::Timeout "20";'
  echo 'Acquire::https::Timeout "20";'
} > "$PROBE_CONF"

BASE=""
for m in $CANDIDATES; do
  m="${m%/}"
  if /usr/lib/apt/apt-helper download-file "$m/kali/dists/kali-rolling/Release" \
       /tmp/.kali-probe >/dev/null 2>&1 && [ -s /tmp/.kali-probe ]; then
    BASE="$m"
    break
  fi
  echo "apt-net: candidate did not serve kali-rolling, skipping -> $m" >&2
done
rm -f /tmp/.kali-probe "$PROBE_CONF"

if [ -z "$BASE" ]; then
  echo "apt-net: ERROR - no kali mirror answered. Tried: $CANDIDATES" >&2
  echo "apt-net: pin another one, e.g. -Mirror aliyun / --build-arg APT_MIRROR=<url>" >&2
  exit 1
fi

HOST=$(printf '%s' "$BASE" | sed -e 's|^[A-Za-z][A-Za-z0-9+.-]*://||' -e 's|/.*$||')
echo "apt-net: using kali mirror $BASE"

# Replace every stock source. kali.sources points at http.kali.org (502 in
# builds) and a second dead entry makes the whole apt-get update fail.
rm -f /etc/apt/sources.list.d/*.sources /etc/apt/sources.list
printf 'deb %s/kali kali-rolling main contrib non-free non-free-firmware\n' \
  "$BASE" > /etc/apt/sources.list

{
  echo 'Acquire::Retries "10";'
  echo 'Acquire::http::Timeout "30";'
  echo 'Acquire::https::Timeout "30";'
  echo 'Acquire::ForceIPv4 "true";'
  if [ "${SAPPER_APT_DIRECT:-0}" = "1" ]; then
    printf 'Acquire::http::Proxy::%s "DIRECT";\n'  "$HOST"
    printf 'Acquire::https::Proxy::%s "DIRECT";\n' "$HOST"
  fi
} > /etc/apt/apt.conf.d/80-sapper-net

# Keep documentation out of the image at the source. Deleting /usr/share/doc in
# a LATER layer only writes a whiteout - the bytes stay in the lower layer and
# the image keeps the weight. path-exclude stops dpkg from unpacking them at all.
{
  echo 'path-exclude=/usr/share/doc/*'
  echo 'path-include=/usr/share/doc/*/copyright'
  echo 'path-exclude=/usr/share/man/*'
  echo 'path-exclude=/usr/share/info/*'
} > /etc/dpkg/dpkg.cfg.d/01-sapper-nodoc
