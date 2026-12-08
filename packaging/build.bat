@echo off
setlocal
chcp 65001 >nul

cd /d "%~dp0\.."

if not exist ".build-venv\Scripts\python.exe" (
    py -3 -m venv .build-venv
    if errorlevel 1 goto failed
)

.build-venv\Scripts\python.exe -m pip install --upgrade pip
if errorlevel 1 goto failed

.build-venv\Scripts\python.exe -m pip install -r requirements-build.txt
if errorlevel 1 goto failed

.build-venv\Scripts\python.exe -m PyInstaller --noconfirm --clean sjzl-csdata-exporter.spec
if errorlevel 1 goto failed

echo.
echo 打包完成：dist\采集数据导出工具.exe
pause
exit /b 0

:failed
echo.
echo 打包失败。请检查 Python 安装及网络连接，然后查看上方错误信息。
pause
exit /b 1
