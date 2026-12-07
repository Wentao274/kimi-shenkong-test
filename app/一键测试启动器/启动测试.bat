@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
if not defined LAUNCHER_PY set "LAUNCHER_PY=3.12"
set "INTERACTIVE=1"
if not "%~1"=="" set "INTERACTIVE=0"
title 深空数能 Kimi K3.1 专项与协议缓存一键测试启动器

echo ================================================================
echo  深空数能 · Kimi K3.1 专项与协议缓存一键测试启动器
echo  目录：%CD%
echo ================================================================

rem ---- 查找 uv ----
set "UV="
where uv >nul 2>nul
if not errorlevel 1 set "UV=uv"
if not defined UV if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not defined UV if exist "%USERPROFILE%\.cargo\bin\uv.exe" set "UV=%USERPROFILE%\.cargo\bin\uv.exe"
if defined UV goto run_uv

if "%INTERACTIVE%"=="0" goto fallback
echo 未找到 uv（Python 环境管理工具）。
set "ANS="
set /p "ANS=是否现在用官方脚本安装 uv？[Y/n] "
if /i "%ANS%"=="n" goto fallback
if /i "%ANS%"=="no" goto fallback
powershell -NoProfile -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not defined UV if exist "%USERPROFILE%\.cargo\bin\uv.exe" set "UV=%USERPROFILE%\.cargo\bin\uv.exe"
if defined UV goto run_uv
echo uv 安装未成功，改用本机 Python。
goto fallback

:run_uv
echo 使用 uv：%UV%（首次运行会自动准备 Python %LAUNCHER_PY% 与依赖 httpx/pyyaml，请稍候）
"%UV%" run --no-project --python %LAUNCHER_PY% --with httpx --with pyyaml python launcher.py %*
set "RC=%ERRORLEVEL%"
goto end

:fallback
rem ---- 兜底：本机 py / python + pip ----
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if defined PY goto have_py
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto have_py
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto have_py
echo 未找到 Python 3.9 及以上版本。请安装 uv（推荐）或从 https://www.python.org 安装 Python 后重试。
set "RC=1"
goto end

:have_py
echo 使用本机 Python：%PY%
%PY% -c "import httpx, yaml" >nul 2>nul
if not errorlevel 1 goto run_py
echo 正在安装依赖：pip install --user -r requirements.txt
%PY% -m pip install --user -r requirements.txt
if not errorlevel 1 goto run_py
echo pip --user 不可用，改为在本文件夹创建虚拟环境 .venv ...
%PY% -m venv .venv
if errorlevel 1 goto pip_fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto pip_fail
set "PY=.venv\Scripts\python.exe"
goto run_py

:pip_fail
echo 依赖安装失败，请检查网络后重试。
set "RC=1"
goto end

:run_py
%PY% launcher.py %*
set "RC=%ERRORLEVEL%"

:end
if "%INTERACTIVE%"=="1" (
  echo.
  echo 启动器已结束，可以关闭此窗口。
  pause
)
endlocal & exit /b %RC%
