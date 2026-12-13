# 运行与修改工作流

## 从一个文件开始

[示例工作区](../examples/quickstart) 包含源文件和一个 v5 工作流。复制目录再试用，避免输出混入源码。也可以在仓库根目录运行以下 PowerShell 命令，单独检查计划。

```powershell
$example = '.\examples\quickstart'
.\.venv\Scripts\flowcraft.exe workflow-validate "$example\复核材料副本.workflow.json" --workspace $example
```

工作流文件中的 `workflow` 保存节点、连线和交付清单，`layout` 保存画布布局。展开「备份材料」可以看到检查原件和复制文件两个步骤。最后一个节点核对生成的副本。命令行的 `workflow-demo` 在独立工作区运行同一个示例。

## 计划和执行

- 在画布上添加节点，或选择「用 AI 生成」。采用建议前，检查输入文件、目标路径和预期交付。工作区中的文件使用相对路径。
- 蓝色实线把上游输出连接到下游输入。灰色虚线只规定先后顺序。多个分支可以使用同一份上游结果。
- 选择「查看计划」，核对网页、内容模型和桌面操作的授权范围。授权只针对本次任务。执行中检查节点状态、步骤进度和最终交付。
- 如果有多份候选数据，按提示选择并核对修改后的步骤。恢复时系统会检查已完成产物和最新检查点。若要手动改图或重新生成计划，先停止原任务，核对先前的写入，再启动新任务。

## 查看和恢复

`workflow-run` 执行已校验的工作流。运行目录由命令输出，以下命令都接受该目录作为参数。

| 命令 | 用途 |
| --- | --- |
| `flowcraft workflow-status` | 查看运行状态和检查点 |
| `flowcraft workflow-cancel` | 请求停止后续动作 |
| `flowcraft workflow-resume` | 从同一次运行最新的有效检查点继续 |

在仓库根目录使用 `.\.venv\Scripts\flowcraft.exe` 调用命令，加 `--help` 查看参数。需要人工审批时，回到原工作台会话处理。遇到写入结果未知、程序尚未回收或模型请求结果未确认时，不要通过重启、换目录或删除账本重试。

## 升级已有安装

本版统一使用 Python 包和命令 `flowcraft`，不再提供旧入口。升级前先在原版本中处理待确认的动作并保留工作区和运行记录。完成安装后重新构建前端。在新工作区中打开工作流和原始材料的副本，先校验再运行。不要把旧运行的检查点或审批直接用于新任务。

| 对接位置 | 当前名称或约定 |
| --- | --- |
| 命令行 | `flowcraft` 或 `python -m flowcraft` |
| 本地 Web 会话 | `X-FlowCraft-Session`、`X-FlowCraft-Local` 和 `X-FlowCraft-Preview-Cursor`，前后端须配套更新 |
| 环境变量 | 日历连接器使用 `FLOWCRAFT_CALDAV_*`，隔离计算使用 `FLOWCRAFT_COMPUTE_DISTRO`。模型设置见 [配置示例](../.env.example) |
| 后台宿主插件 | Python 入口点组 `flowcraft.background_hosts` |
| 工作区 | 中间产物与回收站分别使用 `.flowcraft-artifacts` 和 `.flowcraft-trash`。升级不会自动搬移已有文件 |

## 源码入口

| 内容 | 后端 | 前端 |
| --- | --- | --- |
| 规划和节点定义 | [工作流](../src/flowcraft/workflows) | [编辑器](../frontend/src/workflows) |
| 进度与计划修改 | [执行器](../src/flowcraft/workflows/runner.py) | [运行界面](../frontend/src/runs) |
| 工作台和项目 | [本地 API](../src/flowcraft/web) | [工作台](../frontend/src/workbench) |
