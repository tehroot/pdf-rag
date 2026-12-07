#!/bin/sh
# TA build: Qdrant v1.19.2 (commit 016542aa5deb) from source, twice, with the
# same toolchain: "stock" (unchanged) and "opta" (MaxSim option A patch,
# qdrant-1.19.2-maxsim-option-a.patch). Offline: all crates are vendored
# (cargo vendor on the Mac; the C240 cannot reach GitHub).
#
#   sudo systemd-run --unit=tq-ta-build --collect sh /home/<user>/tq-build/ta_build.sh
#
# Same profile as the official image: release (lto = "fat", codegen-units = 1).
# Differences from the official Dockerfile: no mold linker (not reachable),
# no "stacktrace" feature (needs libunwind-dev from apt), no target-cpu flag
# (the official build sets none). Both trees build the same way, so a
# difference between stock and opta is the patch.
# protoc: the official protoc 21.12 linux-x86_64 release (the version of
# Debian bookworm's protobuf-compiler), downloaded on the Mac, unpacked in
# each tree as .protoc/ (sha256 of the zip 3a4c1e5f…315e8).
#
# Changes nothing on the host except ~/tq-build and a pulled image.
set -u
B=/home/<user>/tq-build
IMG=rust:1.98.1-bookworm
LOG=$B/build.log
{
  echo "## TA build $(date -Is)"
  docker pull -q $IMG || { echo "## end rc=1 (pull)"; exit 1; }
  mkdir -p $B/bin
  for v in stock opta; do
    (
      t0=$(date +%s)
      docker run --rm --network none -v $B/$v:/qdrant -w /qdrant -e CARGO_BUILD_JOBS=48 \
        -e PROTOC=/qdrant/.protoc/bin/protoc -e PROTOC_INCLUDE=/qdrant/.protoc/include $IMG \
        cargo build --release --offline --locked --bin qdrant > $B/build-$v.log 2>&1
      rc=$?
      echo "build $v rc=$rc $(( $(date +%s) - t0 )) s"
      [ $rc -eq 0 ] && cp $B/$v/target/release/qdrant $B/bin/qdrant-$v
    ) &
  done
  wait
  ls -la $B/bin
  sha256sum $B/bin/* 2>/dev/null
  if [ -x $B/bin/qdrant-stock ] && [ -x $B/bin/qdrant-opta ]; then echo "## end rc=0"; else echo "## end rc=1"; fi
} >> $LOG 2>&1
chown -R <user> $B
