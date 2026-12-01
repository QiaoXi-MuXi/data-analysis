@echo off
rem ============================================================
rem  纳米压痕批量分析 - 一键出图
rem  流程: fill_config.bat 导入 Excel -> 用户设置 config.xlsx -> run.bat 出图
rem  参数原样传递, 例如:
rem    run.bat --src "D:\batch" --out "D:\result"
rem    run.bat --config "另一张表.xlsx"
rem    run.bat --no-curves --no-plots
rem ============================================================
setlocal enabledelayedexpansion

cd /d "%~dp0"
title Nanoindentation Analysis

rem ---- 本 BAT 为 GBK：强制 cp936 显示与 Python 输出，退出时还原 ----
set "OLDCP="
for /f "tokens=2 delims=:" %%c in ('chcp') do set "OLDCP=%%c"
set "OLDCP=%OLDCP: =%"
if not "%OLDCP%"=="936" chcp 936 >nul
set "PYTHONIOENCODING=cp936"
set "PYTHONUTF8=0"

echo.
echo  ============================================================
echo    纳米压痕数据分析  Nanoindentation Analysis
echo  ============================================================
echo.

rem ---- 便携 Python: 与本目录同级的 python\ ----
for %%i in ("%~dp0..\python\python.exe") do set "PYEXE=%%~fi"
if not exist "%PYEXE%" (
    echo  [错误] 找不到便携 Python: %PYEXE%
    echo         请保持目录结构: 项目根\python\python.exe
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b 1
)

set "PYTHONNOUSERSITE=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH="
set "PYTHONHOME="

rem ---- 依赖自检: 只读包目录, 不启动 Python ----
if not exist "%~dp0..\python\Lib\site-packages\xlrd" (
    echo  [错误] 便携运行时缺少 xlrd, 无法读取 xls
    echo         请执行:
    echo         "%PYEXE%" -m pip install -r "%~dp0..\python\requirements.txt"
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b 1
)

if not exist "%~dp0config.xlsx" (
    echo  第一次运行: 先双击 fill_config.bat 由 data\ 生成 config.xlsx
)

echo  使用解释器: %PYEXE%
echo.

"%PYEXE%" -B -X utf8 "%~dp0nano_analysis.py" %*
set "RC=%ERRORLEVEL%"

echo.
if not "%RC%"=="0" (
    echo  [失败] 退出码 %RC%, 请查看上方提示; 旧结果与原始数据未被删除。
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b %RC%
)

echo  [完成] 结果表: %~dp0out\nano_results.xlsx
echo         报告: %~dp0out\report.md    汇总: %~dp0out\summary.json
if not defined DATA_ANALYSIS_NO_PAUSE start "" "%~dp0out"
call :restore_cp
exit /b 0

:restore_cp
if defined OLDCP if not "%OLDCP%"=="936" chcp %OLDCP% >nul
goto :eof
