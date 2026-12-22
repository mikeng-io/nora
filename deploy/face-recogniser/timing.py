"""Milliseconds per image and peak memory, for a few sizes and face counts.

    python timing.py

Each case runs in a fresh process so its peak resident memory is its own: the image is
generated in the parent (drawn faces, see synthetic.py) and passed on stdin, the child loads
the models, reads it once to warm up and then five times. A number is only true of the
machine it ran on.
"""

from __future__ import annotations

import json
import os
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

import facerec  # noqa: F401 -- sets OpenCV's limits before cv2 loads

CASES = [  # width, height, faces, face size
    (640, 480, 1, 256),
    (1280, 720, 2, 256),
    (1920, 1080, 6, 256),
    (1080, 1920, 1, 512),
    (4032, 3024, 0, 512),
    (4032, 3024, 1, 512),
    (4032, 3024, 12, 512),
]
RUNS = 5


# This process's own peak. Linux keeps ru_maxrss across exec, so it would report the parent's
# peak from drawing the picture; VmHWM belongs to the new address space.
def _peak_mb() -> float:
    status = Path("/proc/self/status")
    if status.exists():
        line = next(x for x in status.read_text().splitlines() if x.startswith("VmHWM:"))
        return int(line.split()[1]) / 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 / 1024


def _cpus() -> str:
    quota = Path("/sys/fs/cgroup/cpu.max")
    if quota.exists():
        limit, period = quota.read_text().split()
        if limit != "max":
            return f"{int(limit) / int(period):g} (cgroup quota)"
    return f"{os.cpu_count()} (no quota)"


def child() -> None:
    import cv2

    from facerec.engine import Engine
    data = sys.stdin.buffer.read()
    cv2.setNumThreads(int(os.environ.get("FACE_THREADS", "1")))
    engine = Engine(Path(os.environ.get("FACE_MODELS_DIR", "/app/models")))
    loaded = _peak_mb()
    found = len(engine.read(data).faces)
    times = []
    for _ in range(RUNS):
        started = time.perf_counter()
        engine.read(data)
        times.append((time.perf_counter() - started) * 1000)
    print(json.dumps({"found": found, "ms": statistics.median(times), "min_ms": min(times),
                      "loaded_mb": loaded, "peak_mb": _peak_mb()}))


def main() -> None:
    import synthetic
    print(f"threads={os.environ.get('FACE_THREADS', '1')} cpus={_cpus()} "
          f"runs={RUNS} (median)")
    print(f"{'image':>11} {'faces':>5} {'found':>5} {'bytes':>9} {'ms':>8} {'min ms':>8} "
          f"{'models MB':>9} {'peak MB':>8}")
    for width, height, faces, size in CASES:
        data = synthetic.encode(synthetic.scene(width, height, faces, face_size=size))
        out = subprocess.run(  # noqa: S603 -- this script, re-run as its own child
            [sys.executable, __file__, "--child"], input=data, capture_output=True, check=True)
        r = json.loads(out.stdout)
        print(f"{width:>5}x{height:<5} {faces:>5} {r['found']:>5} {len(data):>9} "
              f"{r['ms']:>8.1f} {r['min_ms']:>8.1f} {r['loaded_mb']:>9.0f} {r['peak_mb']:>8.0f}")


if __name__ == "__main__":
    child() if sys.argv[1:] == ["--child"] else main()
