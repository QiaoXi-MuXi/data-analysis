@echo off
setlocal
cd /d "%~dp0"
title 发票验收单

rem ---- 本 BAT 为 GBK：强制 cp936 显示与 Python 输出，退出时还原 ----
set "OLDCP="
for /f "tokens=2 delims=:" %%c in ('chcp') do set "OLDCP=%%c"
set "OLDCP=%OLDCP: =%"
if not "%OLDCP%"=="936" chcp 936 >nul
set "PYTHONNOUSERSITE=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "PYTHONIOENCODING=cp936"

set "PYEXE=%~dp0..\python\python.exe"
if not exist "%PYEXE%" goto missing_python

"%PYEXE%" -B -X utf8 "%~dp0fill_reimbursement.py" %*
set "ER_EXIT=%ERRORLEVEL%"
if "%ER_EXIT%"=="0" goto success
goto failed

:success
echo.
echo  [完成] 退出码 0；生成位置见上方"输出"行（每次运行新建独立目录）。
call :restore_cp
exit /b 0

:missing_python
echo  [错误] 找不到共享解释器: "%PYEXE%"
echo         请把 ER 与项目 python 文件夹一起分发。
set "ER_EXIT=1"

:failed
if "%~1"=="--no-pause" goto exit_now
if defined DATA_ANALYSIS_NO_PAUSE goto exit_now
echo.
echo  [失败] 退出码 %ER_EXIT%，请查看上方提示；模板与旧结果未被改动。
echo.
pause
:exit_now
call :restore_cp
exit /b %ER_EXIT%

:restore_cp
if defined OLDCP if not "%OLDCP%"=="936" chcp %OLDCP% >nul
goto :eof
