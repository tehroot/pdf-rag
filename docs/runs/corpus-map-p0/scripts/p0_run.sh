#!/usr/bin/env bash
# P0 run sequence. Run each block by hand on the named host; nothing here runs as root.
set -euo pipefail
cat <<'EOF'
=== 1. C240 (vector-store): venv + real-summary sample (Qdrant READ ONLY, low rate)
  python3 -m venv ~/p0-bench/.venv
  ~/p0-bench/.venv/bin/pip install 'numpy<2.3' faiss-cpu umap-learn scikit-learn
  cd ~/p0-bench
  .venv/bin/python -I p0_export_sample.py --n 100000 --out summaries_100k
  scp -c aes128-gcm@openssh.com summaries_100k.npy markcardish@10.250.0.2:/srv_big/p0-bench/   # 10 GbE direct link

=== 2. C240 CPU (48 threads = 1 socket; Qdrant keeps the other socket)
  for d in random summaries_100k.npy; do
    .venv/bin/python -I p0_bench.py --backend cpu --target c240-cpu --threads 48 --data $d \
        $( [ $d = random ] && echo --n 1000000 ) --out p0_results.jsonl
  done

=== 3. big-dumb: venv (cuML for CUDA 13; driver 610.43.03 = CUDA 13.3)
  python3 -m venv /srv_big/p0-bench/.venv
  /srv_big/p0-bench/.venv/bin/pip install --extra-index-url=https://pypi.nvidia.com 'cuml-cu13' 'cupy-cuda13x'

=== 4. big-dumb GPUs, one at a time (index: 0 = CMP 065b234b, 1 = A4500, 2 = CMP bde0d3b9)
  cd /srv_big/p0-bench
  for g in "0 cmp170hx-114sm" "2 cmp170hx-108sm" "1 a4500"; do set -- $g
    for d in random summaries_100k.npy; do
      CUDA_VISIBLE_DEVICES=$1 .venv/bin/python -I p0_bench.py --backend gpu --target $2 --data $d \
          $( [ $d = random ] && echo --n 1000000 ) --out p0_results.jsonl
    done
  done
EOF
