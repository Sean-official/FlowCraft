# FlowCraft

FlowCraft 是一款面向 Windows 的可视化工作流工具。你可以用一句话让 AI 生成初稿，也可以直接在画布上连接节点。执行时，每一步的进度都显示在原来的流程图上。遇到不确定的情况，可以先核对数据，再决定怎么继续。

[运行示例](#运行示例) · [工作流操作指南](docs/workflows.md) · [项目技术报告](docs/project-report.md) · [开发与测试](#开发与测试)

> [!WARNING]
> **后台应用操作（Experimental / 实验性）正在开发中。** 仅支持部分应用和任务，请先用文件副本试运行。输入或保存结果不明确时，先核对实际效果，避免重复操作。

[![FlowCraft 完整工作台。左侧为销售月报项目，中间是七个相连的节点，右侧显示四步已完成，正在导出发货清单。](docs/images/workbench.png)](docs/images/workbench.png)

*订单分析运行中。左侧切换项目，中间查看节点和连线，右侧跟踪进度和交付。点击截图可看原图。*

## 一张订单表，三个分支

> 读取销售订单，导出待发货清单，按地区画一张销售额对比图，再按商品统计销量。

在新任务里选择 **用 AI 生成**，输入这样的需求，检查建议后再采用。也可以从 **添加节点** 开始手动搭建。[仓库中的订单示例](examples/orders) 已经配好七个节点，可以直接运行，无需模型。

**在画布上编辑。** 蓝色实线传递数据，灰色虚线规定执行顺序。三个分支共用同一个「读取销售订单」节点。选中「绘制销售额对比图」就能在右侧修改分类列、数值列和图表标题，其他分支不需要改动。

<details>
<summary>查看完整的节点配置界面</summary>

[![选中绘图节点后，右侧显示上游表格、地区列、销售额列和图片保存路径。](docs/images/node-settings.png)](docs/images/node-settings.png)

</details>

**跟踪执行。** 先点 **查看计划**，核对输入文件、输出位置和授权范围。启动后，画布标出已完成、执行中和待执行的节点，右侧列出每一步的进度。运行结束后，可以核对三份交付物。

| 分支 | 处理方式 | 示例结果 |
| --- | --- | --- |
| 发货清单 | 筛选待发货订单，保留订单号、地区、商品和数量 | `发货清单.xlsx`，共 5 条 |
| 地区销售额 | 按地区汇总金额并绘制对比图 | `地区销售额.png`，华东为 530 元 |
| 商品销量 | 按商品汇总数量并降序排列 | `商品销量.csv`，文件夹以 21 件居首 |

## 遇到问题时，先停下来核对

如果一份材料同时包含本月和上月的订单，直接合并会把上月的数据也算进去。下面是一次单独的选表演示。紫色节点正在等待人工核对。选中「本月订单」后，右侧会预览新增的「提取信息」步骤，确认后才继续筛选。

[![完整工作台处于暂停状态。右侧提供本月 12 条和上月 8 条两种选择，并预览新增步骤。](docs/images/review.png)](docs/images/review.png)

你也可以主动控制正在运行的工作流。

1. 点击 **暂停运行**。当前步骤结束后，等状态变为 **已暂停**。如果不改计划，点 **继续运行** 即可。
2. 想换输入、改参数或增删节点时，点 **编辑计划**。选择 **检查修改影响**，核对保留的结果、需要重算的步骤和待执行的步骤，再点 **按新计划继续**。修改只作用于本次运行，原工作流文件保持不变。
3. 可以在已暂停时关闭工作台。重新打开同一项目，从 **待处理的运行** 找回任务，继续执行或编辑计划。

如果修改会影响已完成的写入或改变模型、网页、电脑操作等授权范围，工作台会阻止沿用原运行。**取消运行** 会结束这次任务，无法续跑，也不会撤销已发生的操作。详见[暂停、编辑和恢复](docs/workflows.md#暂停编辑和恢复)。

## 节点能做什么

| 能力 | 常用操作 |
| --- | --- |
| 文件与文档 | 读取、查找、复制、压缩文件，提取文档内容，生成报告 |
| 表格与图表 | 筛选数据、关联表格、分组汇总、计算比率，导出 Excel、CSV 和图表 |
| 网页与 AI | 在授权范围内搜索公开网页、采集详情，让模型从指定材料中提取信息 |
| 后台电脑操作（实验性） | 在私有 Windows 桌面观察应用窗口，执行一次动作，再观察并核对效果 |

后台电脑操作使用 FlowCraft 自带的执行器，无需安装独立的 [BackgroundCU MCP](https://github.com/Sean-official/BackgroundCU-mcp)。浏览器操作需要 Microsoft Edge，部分办公步骤需要本机安装对应应用。私有桌面隔离窗口交互，应用仍可能访问当前账户的文件和网络。

## 运行示例

准备 Windows 10 或 11、Python 3.11 或 3.12、[uv](https://docs.astral.sh/uv/) 和 Node.js 22.12 或更高版本。下载源码，在仓库根目录打开 PowerShell。

```powershell
.\scripts\bootstrap.ps1
$demo = Join-Path $env:TEMP ("FlowCraft-" + [guid]::NewGuid().ToString("N"))
Copy-Item -LiteralPath .\examples\orders -Destination $demo -Recurse
.\scripts\start-ui.ps1 -Workspace $demo
```

启动脚本首次运行会安装前端依赖并构建工作台。打开 [本地工作台](http://127.0.0.1:8765)，在左侧打开 **订单分析.workflow.json**，点击 **查看计划**，再点 **按计划执行**。示例使用 12 条合成订单，结果写到临时副本。无需 API 密钥或 Office。

- 要处理自己的材料，使用 `.\scripts\start-ui.ps1 -ChooseWorkspace` 选择专用工作区。服务只监听本机，请勿将端口暴露到公网。
- 只想检查命令行是否可用，运行 `.\.venv\Scripts\flowcraft.exe workflow-demo`，它会在独立目录中复制并核对示例文件。
- 要用 AI 生成工作流，将 [.env.example](.env.example) 复制为 `.env.local`，填写密钥和可用模型后重启。规划、内容处理和电脑操作可分别配置模型。发送材料、网页内容或窗口截图前请核对授权，真实模型请求可能收费。
- 需要额外的音视频依赖时，运行 `.\scripts\bootstrap.ps1 -Media`。

## 开发与测试

Python 包和命令行都使用 `flowcraft`。后端入口见 [src/flowcraft](src/flowcraft)，前端入口见 [frontend/src](frontend/src)。[开发说明](docs/workflows.md#源码入口)列出了规划器、执行器和画布的源码入口。从早期版本更新时，请先阅读[升级说明](docs/workflows.md#升级已有安装)。

完成 Python 环境安装后，在仓库根目录依次运行以下命令。浏览器测试使用本地 Edge、临时工作区和模拟模型，测试端口为 8774。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
npm.cmd ci --prefix frontend
npm.cmd run build --prefix frontend
npm.cmd run test:e2e --prefix frontend
```

项目代码采用 [MIT 许可证](LICENSE)。随附的公共后缀列表保留其原有许可，详见[第三方说明](THIRD_PARTY_NOTICES.md)。

## 实验结果

研究版在 OfficeBench 和 ToolMaze 上共完成 150 次对照运行。可调整计划在 OfficeBench 通过 20/30 题，ReAct 通过 19/30 题。在 ToolMaze 的 20 个场景中，两组分别通过 10 个和 12 个。仅比较双方都通过的任务，可调整组的 Token 总用量分别减少 19.9% 和 72.6%。

这些实验评估规划策略。后台应用兼容性需要单独验证。详见[实验设计、故障恢复与结果分析](docs/project-report.md#对照实验)。
