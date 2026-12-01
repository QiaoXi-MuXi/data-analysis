@echo off
setlocal

rem ============================================================
rem  CLSM 3D topography - groove width / depth batch measurement
rem  Double-click to run. Options can also be passed:
rem      run.bat --no-plot
rem      run.bat --dir ..\CLSM\data
rem      run.bat --groove-axis vertical
rem      run.bat --samples 3 4
rem      run.bat --strict-inputs
rem      run.bat --clean-out        (explicitly allow clearing out\)
rem  Default: old results in out\ are KEPT. Only files written
rem  this run are replaced. out\runs archives are never deleted.
rem ============================================================

cd /d "%~dp0"
title CLSM groove width / depth - TXT and LSM

rem ---- this .bat is GBK: force cp936 for text and Python, restore on exit ----
set "OLDCP="
for /f "tokens=2 delims=:" %%c in ('chcp') do set "OLDCP=%%c"
set "OLDCP=%OLDCP: =%"
if not "%OLDCP%"=="936" chcp 936 >nul
set "PYTHONIOENCODING=cp936"
set "PYTHONUTF8=0"
set "PYTHONNOUSERSITE=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH="
set "PYTHONHOME="

echo.
echo  ============================================================
echo    CLSM 3D topography - groove width / depth
echo  ============================================================
echo.

rem ---- portable Python lives one level up: ..\python ----
for %%i in ("%~dp0..\python\python.exe") do set "PYEXE=%%~fi"
if not exist "%PYEXE%" (
    echo  [错误] 找不到共享便携解释器: %PYEXE%
    echo          预期目录结构:
    echo              ^<项目^>\python\python.exe
    echo              ^<项目^>\CLSM\run.bat
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    endlocal
    exit /b 1
)

if not exist "%~dp0..\python\Lib\site-packages\numpy" (
    echo  [错误] 便携运行时缺少依赖包, 请运行:
    echo          "%~dp0..\python\python.exe" -m pip install -r "%~dp0..\python\requirements.txt"
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    endlocal
    exit /b 1
)

echo  Python : %PYEXE%
echo  Console: cp936
echo  Inputs : TXT / LSM; same-name TXT takes priority.
echo  Groove: global straight / local normal tracking; quality flags in Excel.
echo  LSM height calibration options are described in README.md.
echo  Unsupported / uncalibrated LSM: skip with reasons; --strict-inputs stops.
echo.

rem ---- cleanup authorisation: keep old results unless confirmed ----
set "CLEANARG="
if not "%~1"=="" for %%a in (%*) do if /i "%%~a"=="--clean-out" set "CLEANARG=--clean-out"
if defined CLEANARG goto :clean_yes
if defined DATA_ANALYSIS_NO_PAUSE goto :clean_keep
if not exist "%~dp0out" goto :clean_keep

echo  ---- 旧结果清理（可选） ----
echo  新结果只会覆盖同名文件；下列旧文件会一直留在 out 目录里。
"%PYEXE%" -B "%~dp0extract_groove.py" --clean-preview
echo.
set "ANS="
set /p "ANS=  清空以上旧结果? 输入 y 确认，直接回车保留 [y/N]: "
if /i "%ANS%"=="y" set "CLEANARG=--clean-out"
if defined CLEANARG echo   [确认] 本次将清理上述旧结果；out\runs 归档保留。
if not defined CLEANARG echo   [保留] 旧结果未清理，只覆盖本次同名文件。
goto :clean_done
:clean_yes
echo  [授权] 命令行指定了 --clean-out，本次清理 out 目录旧结果；out\runs 归档保留。
goto :clean_done
:clean_keep
echo  [保留] 旧结果未清理；无人值守模式需显式加 --clean-out 才会清理。
:clean_done

echo.
echo  正在分析 ...
echo.

"%PYEXE%" -B "%~dp0extract_groove.py" %CLEANARG% %*
set "ERRCODE=%ERRORLEVEL%"

echo.
if not "%ERRCODE%"=="0" goto :failed

echo  [完成] 结果表   : %~dp0out\results\groove_paper_results.xlsx
echo         图表与审计: %~dp0out
if not defined DATA_ANALYSIS_NO_PAUSE start "" "%~dp0out"
call :restore_cp
exit /b 0

:failed
echo  [失败] 退出码 %ERRCODE%，请查看上方日志；旧结果与原始数据未被删除。
echo.
if not defined DATA_ANALYSIS_NO_PAUSE pause
call :restore_cp
exit /b %ERRCODE%

:restore_cp
if defined OLDCP if not "%OLDCP%"=="936" chcp %OLDCP% >nul
goto :eof
