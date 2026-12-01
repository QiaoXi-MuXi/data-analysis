# 启动脚本（run.bat）共同约定

本文件是各分析模块 `run.bat` 的统一口径。模块可以有自己的参数和提示语，但下面七条必须一致；
`check_projects.py` 能自动核对的部分会随根检查一起跑。

## 1. 从脚本目录解析路径

```bat
cd /d "%~dp0"
```

一切相对路径（`data\`、`out\`、配置表）都相对脚本自身目录，双击与在其它目录调用等价。
不要依赖调用者的当前目录，也不要把项目绝对路径写进 BAT。

## 2. 只调用项目共享解释器

```bat
for %%i in ("%~dp0..\python\python.exe") do set "PYEXE=%%~fi"
```

- 不回退系统 Python、不读取用户 `site-packages`（`PYTHONNOUSERSITE=1`）。
- 不自动安装依赖；缺包时打印 `pip install -r python\requirements.txt` 后退出 1。
- 依赖自检只查 `python\Lib\site-packages\<包名>` 目录是否存在，不额外启动解释器。

## 3. 参数原样转发

`%*` 原样传给分析脚本，带空格的路径必须由调用方加引号并保持引号；不重新拼接、不吞参数。
仅当模块保留了旧别名（如 `Ra` 的首个纯数字参数表示每组张数）时，可在转发前做一次显式转换，
并在帮助文本里写明。

## 4. 保留真实退出码

```bat
"%PYEXE%" -B "%~dp0<脚本>" %*
set "RC=%ERRORLEVEL%"
...
exit /b %RC%
```

- `0` 成功；`2` 仅用于「部分完成」（Raman 已定义）；其余非零按失败处理。
- **同一个 `setlocal` 作用域里，不要在 `endlocal` 之后展开 `%RC%`**：变量会被清掉，
  `exit /b %RC%` 退化成 `exit /b`（即 0），自动化会误判成功。要么把 `exit /b %RC%`
  放在 `endlocal` 之前，要么整段写在 `if (...)` 块里（块在解析时已完成展开）。
- 不把 `pause` 的返回值、`start` 的返回值当分析结果。

## 5. 控制台编码：BAT 用 GBK，运行时强制 cp936

BAT 文件按 GBK + CRLF + 无 BOM 保存（`check_projects.py` 会校验）。因为 BAT 里的中文按
当前代码页渲染，在 UTF-8 控制台（`chcp 65001`）下会变成乱码，所以入口先切到 936：

```bat
set "OLDCP="
for /f "tokens=2 delims=:" %%c in ('chcp') do set "OLDCP=%%c"
set "OLDCP=%OLDCP: =%"
if not "%OLDCP%"=="936" chcp 936 >nul
set "PYTHONIOENCODING=cp936"
set "PYTHONUTF8=0"
```

退出前用 `call :restore_cp` 还原调用者的代码页：

```bat
:restore_cp
if defined OLDCP if not "%OLDCP%"=="936" chcp %OLDCP% >nul
goto :eof
```

分析脚本自身的中文输出因此稳定为 GBK，不再取决于用户终端设置。

## 6. 免暂停：`DATA_ANALYSIS_NO_PAUSE`

- 定义了该环境变量即为无人值守：**不 pause、不倒计时、不弹确认、不打开资源管理器、不等待 stdin**。
- 该变量**不是**删除授权：清理类操作（如 CLSM 的 `--clean-out`）必须另有显式参数或人工确认。
- 无人值守模式缺参数时直接给出可执行的命令行示例并返回非零，绝不阻塞等待输入。

## 7. 完成反馈与打开目录

成功时只打印一行状态 + 确切结果路径：

```bat
echo  [完成] 结果: %~dp0out
```

- 只有「双击且交互」时才 `start "" "结果目录"`；带参数调用、`DATA_ANALYSIS_NO_PAUSE` 下都不打开。
- 失败打印 `[失败] 退出码 N` 与下一步提示，旧结果和原始数据保持不动。
- 不再逐条罗列全部产物清单（清单放 README），也不再用 `timeout /t 3` 倒计时。

## 模块差异（允许保留）

| 模块 | 保留的差异 | 原因 |
|---|---|---|
| Ra | 首个纯数字参数=每组张数；读 `ra_config.xlsx` 启用行 | 旧用法，已有用户习惯 |
| Raman | 无参数且有 `stack.xlsx` 时走堆叠；其余模式显式传参 | 旧快捷方式，保留但打印实际模式 |
| CLSM | `--clean-out` 需确认；`--clean-preview` 只读列范围 | 破坏性操作 |
| ER | `--no-pause` 作为首个参数等价于免暂停 | 旧调用约定，保留兼容 |
| sci-pic / SEM | 无参数成功后打开 `out\` | 绘图类交付习惯 |

## 不在本约定内

- 不新建公共启动框架或共享 BAT 库：重复的是十几行环境设置，抽出来反而增加分发时的耦合。
- 不为统一而统一各模块的参数名、默认值和输出布局。
