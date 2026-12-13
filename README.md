# FlowCraft

> [!WARNING]
> **后台应用操作（Experimental / 实验性）正在开发中。**
>
> 后台应用操作只支持部分应用和任务。窗口变化可能导致输入失败或保存结果无法确认。请先用文件副本试运行，结果不明确时先核对目标文件，再决定是否继续。

用自然语言或可视化画布编排 Windows 桌面工作流。你可以先检查 AI 提议的节点和连线，再决定是否运行。运行时，画布显示每一步的状态。需要确认时，工作流可以保留进度，等你核对后继续。

例如，读取订单表，提取商品名和数量，再导出明细。源表只需读取一次，多个后续步骤可以共享同一份结果。

[阅读完整项目报告](docs/project-report.md) · [查看工作流操作说明](docs/workflows.md)

报告介绍计划生成、后台执行与中断恢复，并分析 OfficeBench 和 ToolMaze 共 150 次对照运行的通过率、故障恢复和模型开销。

## 本地启动

使用 Windows 10/11、Python 3.11 或 3.12、[uv](https://docs.astral.sh/uv/) 和 Node.js 22.12 或更高版本。在仓库根目录打开 PowerShell。以下命令使用源码目录运行，请保留前端、脚本和配置目录。

```powershell
.\scripts\bootstrap.ps1
.\.venv\Scripts\flowcraft.exe workflow-demo
.\scripts\start-ui.ps1
```

第二条命令在新的临时工作区创建示例文本，复制为 `archive.txt` 并核对内容。输出 `SUCCEEDED` 表示成功。该示例不需要模型、Office 或外部服务。

启动脚本首次运行会安装前端依赖，随后构建画布。打开 [本地工作台](http://127.0.0.1:8765)。默认工作区是 `.runtime/ui-workspace`。要使用自己的材料，可改用 `.\scripts\start-ui.ps1 -ChooseWorkspace` 选择一个专用文件夹。

### 在画布上试用

把 [示例工作区](examples/quickstart) 整个复制到临时目录，在工作台打开副本。选择 **复核材料副本.workflow.json**，查看计划并执行。完成后核对 `archive.txt` 与 `source.txt`。再次运行可能需要确认覆盖。

### 可选能力

- **AI 生成与内容处理**。将 [.env.example](.env.example) 复制为本地 `.env.local`，配置密钥和账户支持的模型，重启服务。规划、内容处理和电脑操作可使用不同模型。发送材料、页面或窗口截图前请核对授权范围。真实模型请求可能收费。
- **网页和桌面**。浏览器操作需要 Microsoft Edge。Word、Excel 等步骤需要相应的本机应用。后台操作仅支持已接入的应用与任务。FlowCraft 自带工作流执行器，无需安装 BackgroundCU MCP。
- **媒体处理**。需要额外的音视频依赖时运行 `.\scripts\bootstrap.ps1 -Media`。

## 运行边界

服务只监听本机。仅把任务所需的目录设为工作区，先在副本上试运行。私有桌面隔离窗口交互，应用仍可能访问当前账户的文件和网络。不要将本地端口暴露到公网。

暂停时按工作台提示核对输入或批准变更。停止任务不会撤销已经完成的写入。若动作结果不明，请先检查目标应用和文件，保留原运行记录，避免重复提交。

## 开发与测试

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
npm.cmd run build --prefix frontend
npm.cmd run test:e2e --prefix frontend
```

首次单独构建前先执行 `npm.cmd ci --prefix frontend`。浏览器测试使用本地 Edge、临时工作区和模拟模型，测试端口为 8774。请串行运行。

后端入口位于 [src/agentos](src/agentos)，保留原有 Python 包名和 `agentos` 命令。前端位于 [frontend/src](frontend/src)。参见 [v5 示例](examples/quickstart/复核材料副本.workflow.json)。

## 许可

项目代码采用 [MIT 许可证](LICENSE)。随附的公共后缀列表保留其原有许可，详见[第三方说明](THIRD_PARTY_NOTICES.md)。
