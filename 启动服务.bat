@echo off
chcp 65001 >nul
title 启动 Muse2Api 服务
color 0B
echo ========================================================
echo        正在检查并启动 Muse2Api 服务（注册、账号池与接口），请稍候...
echo ========================================================

set "BASE_DIR=%~dp0"
if "%BASE_DIR:~-1%"=="\" set "BASE_DIR=%BASE_DIR:~0,-1%"
for %%I in ("%BASE_DIR%\..") do set "PARENT_DIR=%%~fI"
set "ICLOUD_DIR=%PARENT_DIR%\icloud"

:: 0. 选择真实 Python（跳过 WindowsApps 占位符）+ 项目内依赖
set "PYEXE="
for %%P in (
    "%BASE_DIR%\.venv\Scripts\python.exe"
    "D:\Program Files (x86)\Python313\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
) do (
    if not defined PYEXE if exist %%~P set "PYEXE=%%~P"
)
if not defined PYEXE (
    for /f "delims=" %%P in ('where python 2^>nul ^| findstr /v /i "WindowsApps"') do (
        if not defined PYEXE set "PYEXE=%%P"
    )
)
if not defined PYEXE (
    echo [X] 未找到可用的 Python，请先安装 Python 3.10+
    pause
    exit /b 1
)
set "SITE_PKGS=%BASE_DIR%\.venv\Lib\site-packages"
if exist "%SITE_PKGS%" set "PYTHONPATH=%SITE_PKGS%;%PYTHONPATH%"
echo [OK] Python: %PYEXE%

:: 1. 检查并启动 iCloud 邮件中继服务 (端口 4173)
netstat -ano | findstr :4173 | findstr LISTENING >nul
if %errorlevel% equ 0 (
    echo [OK] iCloud 邮箱服务已在运行 (端口: 4173)
) else (
    if exist "%ICLOUD_DIR%\src\server.mjs" (
        echo [..] 正在启动 iCloud 邮箱服务 (端口: 4173)...
        start "iCloud-Service" /min cmd /c "cd /d "%ICLOUD_DIR%" && node src/server.mjs"
        ping 127.0.0.1 -n 3 >nul
    ) else (
        echo [!] 未检测到 ..\icloud 目录，跳过 4173 服务启动
    )
)

:: 2. 检查并启动 Muse2Api 服务 (端口 8766)：管理界面 + /v1 接口
netstat -ano | findstr :8766 | findstr LISTENING >nul
if %errorlevel% equ 0 (
    echo [OK] Muse2Api 服务已在运行 (端口: 8766)
) else (
    echo [..] 正在启动 Muse2Api 服务 (端口: 8766)...
    start "Muse2Api" /min cmd /c "cd /d "%BASE_DIR%" && set "PYTHONPATH=%SITE_PKGS%" && ""%PYEXE%"" start_webui.py --port 8766 --no-browser"
    ping 127.0.0.1 -n 4 >nul
)

:: 3. 打开浏览器
echo [..] 正在打开浏览器: http://127.0.0.1:8766
start http://127.0.0.1:8766

echo ========================================================
echo [OK] Muse2Api 服务启动完成！
echo      1. 管理界面:        http://127.0.0.1:8766
echo      2. 接口地址:        http://127.0.0.1:8766/v1  (请求头带 API 密钥)
echo      3. iCloud 邮箱控制台: http://127.0.0.1:4173/tasks
echo ========================================================
echo 本窗口将在 5 秒后自动关闭，后台服务会持续保持运行...
ping 127.0.0.1 -n 6 >nul
