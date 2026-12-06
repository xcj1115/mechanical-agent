# Mechanical Agent

Mechanical Agent 是面向 SolidWorks 和 AutoCAD 的 Windows 桌面工作台。它能从 SolidWorks 模型生成可编辑的工程审阅图，也能依据有足够尺寸证据的图纸重建原生零件。

**当前版本 v0.8.62 · Windows x64**

![Mechanical Agent v0.8.62 工作台](docs/images/workbench.png)

## 能做什么

| 流程 | 输入 | 输出 |
| --- | --- | --- |
| 模型出图 | SolidWorks 零件或装配 | `SLDDRW`、`DWG`、`DXF`、`PDF` 审阅图，附执行报告 |
| 图纸建模 | 有完整尺寸依据的 `DWG`、`DXF`，典型输入是等厚通孔板 | 可编辑的 `SLDPRT`，附草图约束和原生重开验证 |
| PDF、照片建模 | 单页 PDF 或单张图纸照片，按支持件型识别 | 证据充分时生成 `SLDPRT`，证据缺失时保留阻断原因 |

工作台还提供项目与历史管理、任务摘要、CAD 画面、PDF 预览和多轮模型对话。本地执行无需 API Key。模型协作可按阶段选用不同模型，并将任务所需证据发给已配置的服务。

## 安装与开始

1. 在仓库的 **Releases** 中打开 **v0.8.62**，下载 Windows x64 安装包和同名的 `.sha256` 校验文件。安装包未做数字签名。
2. 用 PowerShell 执行 `Get-FileHash .\Mechanical-Agent-0.8.62-x64-Setup.exe -Algorithm SHA256`，核对输出与校验文件，随后运行安装包。
3. 在 **设置 → CAD 环境** 启动或检查本机 CAD。AutoCAD 和 SolidWorks 需单独安装。每种 CAD 保持一个运行实例，并和工作台使用同一 Windows 会话及权限。
4. 选择 **模型出图** 或 **图纸建模**，添加源文件，指定保存目录并运行。通过校验的文件位于当次任务的 `CAD产物` 目录。

本版真机验证组合为 **AutoCAD 2026** 与 **SolidWorks 2024 SP0.1**。版本下拉会列出检测到的本机安装。其余年版的建模、出图及回读仍待对应环境验证。输出图纸供工程审阅，制造放行需工程人员确认。模型渲染与数值仿真处于规划阶段。

[完整使用指南](docs/使用指南.md) · [开发与构建](docs/开发与构建.md) · [MCP 接入](docs/MCP.md) · [版本记录](CHANGELOG.md)

本项目尚未声明开源许可证。第三方组件的许可及声明见安装版随附文件及 v0.8.62 Release 附带的第三方声明归档。
