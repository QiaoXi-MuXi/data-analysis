@echo off
rem ============================================================
rem  Zygo 面粗糙度 Ra 提取 - 一键启动
rem  双击读取 ra_config.xlsx 的全部启用行，无需输入参数
rem  也可命令行传参:  run.bat 3          (每区域 3 张)
rem                    run.bat --batch 3 --no-plot
rem ============================================================
setlocal enabledelayedexpansion

cd /d "%~dp0"
title Zygo Ra 提取

rem ---- 本 BAT 为 GBK：强制 cp936 显示与 Python 输出，退出时还原 ----
set "OLDCP="
for /f "tokens=2 delims=:" %%c in ('chcp') do set "OLDCP=%%c"
set "OLDCP=%OLDCP: =%"
if not "%OLDCP%"=="936" chcp 936 >nul
set "PYTHONIOENCODING=cp936"
set "PYTHONUTF8=0"

echo.
echo  ============================================================
echo    Zygo BMP / DAT 粗糙度分析
echo  ============================================================
echo.

rem ---- 便携 Python: 与本目录同级的 python\ 文件夹 (整个父目录一起拷走即可迁移) ----
for %%i in ("%~dp0..\python\python.exe") do set "PYEXE=%%~fi"
if not exist "%PYEXE%" (
    echo  [错误] 找不到便携 Python: %PYEXE%
    echo         请保持目录结构不变:
    echo             ^<任意位置^>\python\python.exe
    echo             ^<任意位置^>\Ra\run.bat
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b 1
)

rem 只用运行时自带的包, 不读本机用户 site-packages
set "PYTHONNOUSERSITE=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH="
set "PYTHONHOME="

rem ---- 依赖自检: 只看包目录在不在, 不启动 python (快 0.3 s) ----
if not exist "%~dp0..\python\Lib\site-packages\numpy" (
    echo  [错误] 便携运行时缺少依赖包, 请执行:
    echo         "%~dp0..\python\python.exe" -m pip install -r "%~dp0..\python\requirements.txt"
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b 1
)

echo  使用解释器: %PYEXE%
echo  控制台代码页: cp936    输出编码: %PYTHONIOENCODING%
echo.

rem ---- 每个区域几张图 ----
rem 三种写法: run.bat 3 / run.bat --batch 3 / 双击读取配置
set "BATCH_ARGS="
if "%~1"=="" goto :args_ready

rem 第一个参数是纯数字时视为每个区域的图片数, 其余参数原样传给 Python
echo %~1|findstr /r /c:"^[1-9][0-9]*$" >nul
if errorlevel 1 goto :pass_all

set "N=%~1"
set "REST="
shift
:collect_rest
if "%~1"=="" goto :collect_done
set "REST=!REST! "%~1""
shift
goto :collect_rest
:collect_done
set "BATCH_ARGS=--batch %N%!REST!"
goto :args_ready

:pass_all
set "BATCH_ARGS=%*"
goto :args_ready

:args_ready

rem ---- 运行主脚本 ----
"%PYEXE%" -B "%~dp0extract_ra.py" %BATCH_ARGS%
set "ERRCODE=%ERRORLEVEL%"

echo.
if not "%ERRCODE%"=="0" (
    echo  [失败] 退出码 %ERRCODE%, 请查看上方提示; 旧结果与原始数据未被删除。
    echo.
    if not defined DATA_ANALYSIS_NO_PAUSE pause
    call :restore_cp
    exit /b %ERRCODE%
)

echo  [完成] 结果表: %~dp0ra_results.xlsx
echo         图像目录: %~dp0out
echo         配置表: %~dp0ra_config.xlsx (改完保存后重新双击本入口)
if "%~1"=="" if not defined DATA_ANALYSIS_NO_PAUSE start "" "%~dp0out"
call :restore_cp
exit /b 0

:restore_cp
if defined OLDCP if not "%OLDCP%"=="936" chcp %OLDCP% >nul
goto :eof
