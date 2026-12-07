#!/usr/bin/env python3
"""TP: sample /proc/diskstats every 2 ms until SIGTERM or SIGINT. Only reads.

  tp_sample.py OUTFILE DISK [DISK ...]      e.g. nvme1n1 sdg sdh

One line per sample: CLOCK_MONOTONIC ns, then for each disk
  reads_completed  sectors_read  ms_reading  in_flight
(/proc/diskstats fields 4, 6, 7 and 12). The in-flight count is the
queue depth at the device; the sampler finds the depth that the reads
actually reach. The full pass also has the exact block trace.
"""
import signal
import sys
import time

stop = False


def on_signal(*_):
    global stop
    stop = True


def main():
    out, disks = sys.argv[1], sys.argv[2:]
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    with open(out, "w") as f:
        f.write("# ns " + " ".join(f"{d}:reads,sectors,ms,inflight" for d in disks) + "\n")
        while not stop:
            t = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
            cols = {}
            with open("/proc/diskstats") as ds:
                for line in ds:
                    p = line.split()
                    if p[2] in disks:
                        cols[p[2]] = f"{p[3]},{p[5]},{p[6]},{p[11]}"
            f.write(f"{t} " + " ".join(cols.get(d, "-") for d in disks) + "\n")
            time.sleep(0.002)


if __name__ == "__main__":
    main()
