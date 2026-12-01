@echo off
setlocal

rem ============================================================
rem  Raman 绘图
rem
rem  双击（无参数）:
rem     stack.xlsx 存在 -> 堆叠对照出图（旧快捷方式保留）
rem     否则            -> 单谱模式，自动取数据波数范围 + 自适应阈值
rem                        （不再询问区间/阈值，跑完即可复看）
rem
rem  显式参数（任何模式都不再弹出提问）:
rem     run.bat --auto-window
rem     run.bat --xmin 100 --xmax 1700 --height 80
rem     run.bat --stack stack.xlsx
rem     run.bat --compare compare.xlsx
rem     run.bat --montage [montage.xlsx]
rem     run.bat --batch-display [batch_display.xlsx]
rem  其他模式必须显式指定，不会因为 compare.xlsx / montage.xlsx
rem  这类文件存在而自动切换。
rem ============================================================

cd /d "%~dp0"
title Raman 光谱绘图

rem ---- 本 BAT 为 GBK：强制 cp936 显示与 Python 输出，退出时还原 ----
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

rem ---- 共享便携解释器：与项目目录同级 python\ ----
for %%i in ("%~dp0..\python\python.exe") do set "PY=%%~fi"
if not exist "%PY%" (
    echo.
    echo  [错误] 找不到共享便携解释器: %PY%
    echo         请把项目与 python 文件夹一起复制或迁移。
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b 1
)

if not "%~1"=="" goto :cli

if not exist "%~dp0data" (
    echo.
    echo  [错误] 找不到 data 文件夹
    echo         请把光谱 txt 放进 data 文件夹后再运行。
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b 1
)

set "DATA_N=0"
for %%f in (data\*.txt) do if exist "%%f" set /a DATA_N+=1
if "%DATA_N%"=="0" (
    echo.
    echo  [错误] data 文件夹里没有 txt 文件
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b 1
)

if exist "stack.xlsx" goto :stacked

echo.
echo  模式: 单谱（无参数默认；区间与阈值自动）
echo.
set "OUTDIR=%~dp0out\single"
"%PY%" -B "%~dp0plot_raman.py" --auto-window --src "%~dp0data" --out "%OUTDIR%"
set "RC=%ERRORLEVEL%"
goto :done

:stacked
echo.
echo  模式: 堆叠（检测到 stack.xlsx，沿用旧快捷方式）
echo  需要单谱或其它模式请显式传参，例如 run.bat --auto-window
echo.
set "OUTDIR=%~dp0out\stack"
"%PY%" -B "%~dp0plot_raman.py" --stack "%~dp0stack.xlsx" --src "%~dp0data" --out "%OUTDIR%"
set "RC=%ERRORLEVEL%"
goto :done

:cli
echo.
"%PY%" -B "%~dp0plot_raman.py" %*
set "RC=%ERRORLEVEL%"
set "OUTDIR="
goto :done

:done
if "%RC%"=="0" goto :ok
if "%RC%"=="2" goto :partial
echo.
echo  [失败] 退出码 %RC%，请查看上方日志；已有结果未被删除。
if not defined DATA_ANALYSIS_NO_PAUSE pause
call :restore_cp
exit /b %RC%

:partial
echo.
echo  [部分完成] 退出码 2：部分谱未写出图像，能写的已生成。
if defined OUTDIR goto :partial_path
echo  结果目录见上方 "->" 行。
call :restore_cp
exit /b 2
:partial_path
echo  结果: %OUTDIR%
if not defined DATA_ANALYSIS_NO_PAUSE start "" "%OUTDIR%"
call :restore_cp
exit /b 2

:ok
if defined OUTDIR goto :ok_path
echo.
echo  [完成] 退出码 0，结果路径见上方 "->" 行。
call :restore_cp
exit /b 0
:ok_path
echo.
echo  [完成] 结果: %OUTDIR%
if not defined DATA_ANALYSIS_NO_PAUSE start "" "%OUTDIR%"
call :restore_cp
exit /b 0

:restore_cp
if defined OLDCP if not "%OLDCP%"=="936" chcp %OLDCP% >nul
goto :eof
