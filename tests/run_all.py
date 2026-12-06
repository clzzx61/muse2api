"""一键运行全部离线测试。

用法：python tests/run_all.py
所有测试只连接本机模拟服务，不访问任何真实站点，也不会发起注册。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = [
    "test_onboarding_smoke.py",
    "test_runner_smoke.py",
    "test_webui_smoke.py",
    "tests/test_pool_session.py",
    "tests/test_gateway.py",
    "tests/test_api.py",
]


def main() -> int:
    failed = []
    for name in TESTS:
        started = time.time()
        proc = subprocess.run([sys.executable, str(ROOT / name)], cwd=str(ROOT),
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        summary = [line for line in proc.stdout.splitlines()
                   if "通过" in line and "/" in line]
        status = "通过" if proc.returncode == 0 else "失败"
        print(f"[{status}] {name}  {int(time.time() - started)}s  {summary[-1] if summary else ''}")
        if proc.returncode != 0:
            failed.append(name)
            print(proc.stdout[-1500:])
            print(proc.stderr[-1500:])
    print("=" * 50)
    if failed:
        print(f"失败 {len(failed)} 项：{', '.join(failed)}")
        return 1
    print(f"全部 {len(TESTS)} 个测试文件通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
