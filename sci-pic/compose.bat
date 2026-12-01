@echo off
setlocal
rem SCI 多面板组图入口：复用项目共享解释器，不回退系统 Python，不自动安装依赖。
cd /d "%~dp0"

rem ---- 本 BAT 为 GBK：强制 cp936 显示与 Python 输出，退出时还原 ----
set "OLDCP="
for /f "tokens=2 delims=:" %%c in ('chcp') do set "OLDCP=%%c"
set "OLDCP=%OLDCP: =%"
if not "%OLDCP%"=="936" chcp 936 >nul
set "PYTHONIOENCODING=cp936"

for %%i in ("%~dp0..\python\python.exe") do set "PYEXE=%%~fi"
if not exist "%PYEXE%" (
    echo [错误] 找不到共享解释器: "%PYEXE%"
    echo         请把 sci-pic 与项目 python 文件夹一起分发。
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b 1
)
set "PYTHONNOUSERSITE=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "PYTHONUTF8=1"
"%PYEXE%" -s -B "%~dp0composite.py" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo [失败] 退出码 %RC%，请查看上方提示；原始图片与旧结果未被改动。
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b %RC%
)
echo.
echo [完成] 结果: %~dp0out
if "%~1"=="" if not defined DATA_ANALYSIS_NO_OPEN if not defined DATA_ANALYSIS_NO_PAUSE start "" "%~dp0out"
call :restore_cp
exit /b %RC%

:restore_cp
if defined OLDCP if not "%OLDCP%"=="936" chcp %OLDCP% >nul
goto :eof
