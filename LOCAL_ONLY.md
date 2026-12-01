# 本地专用目录登记（2026-11-28）

工作区里除已纳入版本库的模块外，还有一批本地目录。本文件只登记归属与用途，**不删除、不移动、
不打包、不强行加入版本库**。没有明确结论前，它们既不进入 `README.md` 的模块表，也不进入
`package.bat` 的打包清单和 `check_projects.py` 的模块登记。

| 目录 / 文件 | 性质 | 归属与处理 |
|---|---|---|
| `SEM/` | 候选模块（含 README/TASKS、`sem_workflow.py`、`sem_config.xlsx`、`tests/`） | **2026-11-28 评估结论：暂不纳入产品。** 证据：`tests/` 15 例全过、`run.bat --help` 可用；但 `run.bat` 成功后无条件 `pause`（连 `--help` 也停），未遵循 `BAT_CONVENTIONS.md` 的免暂停/双击才暂停规则，且 `data/`、`out/` 为本地数据。维持独立入口，不进根 README 模块表、打包清单和根检查；纳入前需先确认维护承诺并重写 `run.bat`。 |
| `Nano/` | 单个 `style_integration.py` | **2026-11-28 复核：保留，不归档、不删除。** 它不是旧副本，而是有意保留的兼容 shim（转发到 `Nanoindentation Analysis/nano_style.py`），`sci-pic/tests/test_style_integration.py` 按路径加载它；删除会让既有测试失效。随样式包一起提交时保留原路径。 |
| `1127/` | 一次性证据抽取实验（`_*.py` 探针脚本、`power-step+Accs*.wip` 407 MB、解包目录） | 与正式模块无关的临时分析；`.wip` 已在忽略规则内，整目录另加忽略，只留本机。 |
| `_test_wip_extract_v3/`、`_verify_out_v4/`、`_style_p3_test/`、`Raman_wip_out/` | 同一批 WIP 抽取、样式改版与校验的中间输出 | **2026-11-28 已清理**（连同下表缓存共释放约 0.87 GB），原始扫描与正式结果不受影响。旧的 `_style_p4_test/`、`_scipic_p4_test/` 残件同日删除；相关用例已改为在系统临时目录建沙箱（`tempfile.TemporaryDirectory`），跑完自动删除，不再在项目根目录留目录。 |
| `_wip_env/`、`_wip_env312/`、`_wip_uv/`、`_uv_cache/` | 临时 Python 虚拟环境与 uv 缓存 | **2026-11-28 已清理**；`Raman/wip_extract.py` 文档串里仍以 `_wip_uv\Scripts\python.exe` 举例，属文字示例，不影响运行。 |
| `2026-11-22/`、`20261123/` | 仪器原始采集目录（超景深、Raman） | 已由 `*.wip` 与日期目录规则排除；只读保留。 |
| `.local-archive/`、`.acl-recovery/` | 历史归档、权限恢复记录 | 已在忽略规则内，公开仓库不含。 |
| `out/`（根目录）、各模块 `out/` | 运行结果 | 已在忽略规则内；本轮验收全部使用隔离临时目录，未改动任何正式 `out/`。 |

## 待纳入版本库的代码（不属本轮）

以下内容看着像正式代码而不是本地垃圾，只是此前一直未提交。本轮只登记，不代为 `git add`：

- `plot_style/`：根目录共享出图样式包，Raman、Nanoindentation、sci-pic 都依赖它（README「统一出图样式」一节已按它书写），属于应当随仓库同步的内容。
- `Raman/_style_resolve.py`、`sci-pic/style_integration.py`、`Nanoindentation Analysis/nano_style.py`：上述样式包在各模块的接入层。
- `Raman/wip_extract.py`、`Raman/tests/test_style_*.py`、`Raman/tests/test_auto_window.py`、`gui/tests/test_raman_modes.py` 等测试：属于该模块的回归用例，随模块一起提交。
- `sci-pic/templates/.backups/`：配置表修改前备份，已加忽略，不入库。

提交这些文件前需单独确认一次（尤其是 `wip_extract.py` 是否有长期价值），不要与本轮入口改造混在同一个提交里。

## 归属判定原则

- 「代码存在」不等于「应纳入产品」：SEM 只有在确定支持承诺、写清 README/打包/检查之后才算正式模块。
- `data/`、`out/`、日期目录、`*.wip` 等规则之外新增的临时目录，先在此登记再决定是否加忽略。
- 本文件本身随仓库同步，用于说明「本机有、仓库没有」的内容，避免下次误判为遗漏。

