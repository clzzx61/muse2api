#!/usr/bin/env python3
"""服务一键启动脚本：检查依赖 → 启动管理界面与接口服务。

用法：
    python start_webui.py                              # 默认 127.0.0.1:8766
    python start_webui.py --port 9000                  # 自定义端口
    python start_webui.py --host 0.0.0.0 --port 8766   # 内网监听

启动后：
    管理界面  http://127.0.0.1:8766
    接口地址  http://127.0.0.1:8766/v1   （其他项目调用，请求头带 API 密钥，见 docs/接口说明.md）

没有真实账号又想体验完整流程时，先设置环境变量 MUSEAPI_DRIVER=mock 再启动，
服务会使用离线模拟实现，不连接任何外部服务。
"""
from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from pathlib import Path

# Windows 控制台 GBK 编码兼容：强制 UTF-8 输出
if sys.platform.startswith("win"):
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1,::1")
    os.environ.setdefault("no_proxy", "localhost,127.0.0.1,::1")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent

# 依赖随项目走：优先加载项目内 .venv 的 site-packages，避免污染/依赖系统 Python。
# 这样即使系统 python 没装依赖，只要项目内 .venv 已装好即可直接启动。
_VENV_SITE = ROOT / ".venv" / "Lib" / "site-packages"
if _VENV_SITE.is_dir() and str(_VENV_SITE) not in sys.path:
    sys.path.insert(0, str(_VENV_SITE))


def _find_system_python() -> str:
    """在系统的可执行文件搜索路径里找一个真实的 Python，跳过 WindowsApps 占位符。

    逐个目录查找，而不是只取第一个匹配项：Windows 上占位程序所在的目录
    常常排在前面，只取第一个会一直停在占位程序上。
    找不到返回空字符串。不写死任何安装路径，换一台电脑同样适用。
    """
    import os

    for folder in (os.environ.get("PATH") or "").split(os.pathsep):
        base = Path(folder.strip().strip('"'))
        if not folder.strip() or "WindowsApps" in folder or not base.is_dir():
            continue
        for name in ("python.exe", "python3.exe", "python"):
            cand = base / name
            if cand.is_file():
                return str(cand)
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1", help="监听地址 (默认 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8766, help="监听端口 (默认 8766)")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--reload", action="store_true", help="开发模式 (代码改动自动重启)")
    args = ap.parse_args()

    # 确保依赖装了；缺失时仅安装到项目内 .venv，绝不写入系统 Python。
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
        import curl_cffi  # noqa: F401
    except ImportError:
        print("[!] 缺少依赖，正在安装到项目内 .venv ...")
        import subprocess
        py = sys.executable
        # 若当前解释器是 WindowsApps 占位符（运行后只会打开应用商店），改用系统里真实的 Python。
        if "WindowsApps" in py:
            import shutil
            py = _find_system_python()
            if not py:
                raise SystemExit("[X] 没有找到可用的 Python，请先安装 Python 3.10+ 并勾选加入 PATH")
        venv_dir = ROOT / ".venv"
        if not (venv_dir / "Scripts" / "python.exe").is_file():
            subprocess.check_call([py, "-m", "venv", str(venv_dir)])
        site = venv_dir / "Lib" / "site-packages"
        if str(site) not in sys.path:
            sys.path.insert(0, str(site))
        subprocess.check_call([
            py, "-m", "pip", "install", "--target", str(site),
            "-r", str(ROOT / "requirements.txt"),
        ])
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401

    sys.path.insert(0, str(ROOT))
    import uvicorn

    url = f"http://{args.host if args.host != '0.0.0.0' else '127.0.0.1'}:{args.port}/"
    print(f"\n🔔 Muse2Api 启动中...")
    print(f"   管理界面: {url}")
    print(f"   接口地址: {url}v1   (请求头带 API 密钥，详见 docs/接口说明.md)\n")

    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    uvicorn.run(
        "webui.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )


if __name__ == "__main__":
    main()
