#!/bin/sh
# TB build: Qdrant v1.19.2 with the GATED MaxSim option A patch
# (qdrant-1.19.2-maxsim-option-a-gated.patch), binary "optg".
#
#   sudo systemd-run --unit=tq-tb-build --collect sh /home/<user>/tq-build/tb_build.sh
#
# The tree "optg" is a copy of the "opta" tree (with its target/, so only the
# changed crates and the final fat-LTO link run again; inside the container
# the tree is at /qdrant, so the cargo paths do not change). In the copy, the
# option A patch is reversed and the gated patch applied. Same image, flags
# and profile as ta_build.sh. The opta tree and the binaries in bin/ stay.
#
# Changes nothing on the host except ~/tq-build.
set -u
B=/home/<user>/tq-build
IMG=rust:1.98.1-bookworm
LOG=$B/build-tb.log
{
  echo "## TB build $(date -Is)"
  if [ ! -d $B/optg ]; then
    cp -a $B/opta $B/optg || { echo "## end rc=1 (copy)"; exit 1; }
    (cd $B/optg && patch -R -p1 < $B/option-a.patch && patch -p1 < $B/option-a-gated.patch) \
      || { echo "## end rc=1 (patch)"; exit 1; }
  fi
  grep -c "batches_score_points" $B/optg/lib/quantization/src/encoded_vectors.rs \
    $B/optg/lib/quantization/src/encoded_vectors_tq.rs \
    $B/optg/lib/segment/src/vector_storage/quantized/quantized_multivector_storage/mod.rs
  t0=$(date +%s)
  docker run --rm --network none -v $B/optg:/qdrant -w /qdrant -e CARGO_BUILD_JOBS=96 \
    -e PROTOC=/qdrant/.protoc/bin/protoc -e PROTOC_INCLUDE=/qdrant/.protoc/include $IMG \
    cargo build --release --offline --locked --bin qdrant > $B/build-optg.log 2>&1
  rc=$?
  echo "build optg rc=$rc $(( $(date +%s) - t0 )) s"
  tail -3 $B/build-optg.log
  [ $rc -eq 0 ] && cp $B/optg/target/release/qdrant $B/bin/qdrant-optg
  sha256sum $B/bin/* 2>/dev/null
  if [ $rc -eq 0 ]; then echo "## end rc=0"; else echo "## end rc=1"; fi
} >> $LOG 2>&1
chown -R <user> $B
