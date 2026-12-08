"""并行跑全量测试：每个测试文件一个 pytest 进程，最后汇总。

用法（在仓库根目录下，用装好 requirements.txt 的 Python）：
    python scripts/run_tests_parallel.py [-j 进程数] [pytest 额外参数...]

每个进程由 tests/conftest.py 各自建一个临时 DATA_DIR，数据库互不影响。
同一个文件里的测试仍按原顺序在同一进程里跑（文件内的测试可能互相依赖）。
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUMMARY_RE = re.compile(r"(\d+) (passed|failed|error|errors|skipped|xfailed|xpassed)")


def run_file(path: Path, extra: list[str]) -> tuple[Path, int, str, float]:
    start = time.time()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(path.relative_to(ROOT)), *extra],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    return path, proc.returncode, proc.stdout + proc.stderr, time.time() - start


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 4)
    args, extra = parser.parse_known_args()

    files = sorted((ROOT / "tests").glob("test_*.py"))
    totals: dict[str, int] = {}
    failed: list[tuple[Path, str]] = []
    start = time.time()
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(run_file, f, extra) for f in files]
        for fut in as_completed(futures):
            path, code, out, secs = fut.result()
            lines = out.strip().splitlines()
            tail = next((ln.strip() for ln in reversed(lines) if SUMMARY_RE.search(ln)), lines[-1] if lines else "")
            for num, kind in SUMMARY_RE.findall(tail):
                kind = "errors" if kind in ("error", "errors") else kind
                totals[kind] = totals.get(kind, 0) + int(num)
            mark = "OK  " if code in (0, 5) else "FAIL"
            print(f"{mark} {path.name:45s} {secs:5.1f}s  {tail}", flush=True)
            if code not in (0, 5):
                failed.append((path, out))

    print("=" * 70)
    for path, out in failed:
        print(f"----- {path.name} -----")
        lines = out.strip().splitlines()
        print("\n".join(lines[-40:]))
    summary = ", ".join(f"{v} {k}" for k, v in sorted(totals.items()))
    print(f"合计：{summary}（{len(files)} 个文件，{time.time() - start:.1f} 秒，{args.jobs} 个进程）")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
