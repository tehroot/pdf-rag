#!/bin/sh
# T0 items that need root. The user runs this script; Claude does not
# hold the sudo password.
#
#   ssh -t -J root@10.30.0.1 -o HostKeyAlias=192.168.1.166 \
#       <user>@10.40.0.167 'sudo sh ~/tq-t0/t0_sudo.sh'
#
# Changes to the host: installs the Debian packages linux-cpupower
# (gives turbostat) and linux-perf (gives perf, used in T3). Nothing else
# is changed. Qdrant is only read (its binary and its image metadata).
# The output goes to ~/tq-t0/sudo-2026-11-01.txt for Claude to read.
set -u
OUT=/home/<user>/tq-t0/sudo-2026-11-01.txt
B=/home/<user>/bench-2026-10-11
{
  echo "## packages"
  apt-get install -y linux-cpupower linux-perf >/dev/null 2>&1 && echo "installed: linux-cpupower linux-perf"
  dpkg -l linux-cpupower linux-perf 2>/dev/null | awk '/^ii/ {print $2, $3}'

  echo "## T0 step 5: does the Qdrant binary have symbols?"
  P=$(pgrep -x qdrant | head -1)
  file -L /proc/"$P"/exe
  readelf -S /proc/"$P"/exe | grep -E 'symtab|debug' || echo "no .symtab and no .debug sections"

  echo "## image digest (condition to keep fixed)"
  docker image inspect qdrant/qdrant:v1.19.2 --format '{{index .RepoDigests 0}}'
  docker ps --format '{{.Names}} {{.Image}} {{.Status}}'

  echo "## DIMM speed (explains the bandwidth drop)"
  dmidecode -t memory | grep -E '^\s+(Locator|Size|Speed|Configured Memory Speed|Rank|Part Number):' \
    | grep -v 'No Module'

  echo "## T0 step 3: clock during the 48-thread kernels (turbostat summary)"
  cd "$B" || exit 1
  for k in fma256 fma512 vnni512; do
    echo "### $k"
    turbostat --quiet --Summary --show Busy%,Bzy_MHz,Avg_MHz,PkgWatt \
      runuser -u <user> -- env OMP_NUM_THREADS=48 OMP_PLACES=cores \
      OMP_PROC_BIND=spread ./peak "$k" 2>&1
  done
} > "$OUT" 2>&1
chown <user> "$OUT"
echo "done: $OUT"
