# Mechanical Agent Pro v0.9.22

**Windows x64 · 加密商用版 · 需要单独激活**

在 [GitHub Releases](https://github.com/xcj1115/mechanical-agent/releases/tag/v0.9.22) 下载 `Mechanical-Agent-Pro-0.9.22-x64-Setup.exe`。首次使用请导出申请文件，私下联系销售方获取授权。请勿在公开的 Issues 中上传申请文件、授权文件或工程数据。

### 本版更新

- 可在同一对话中查看图纸、讨论方案，再切换到模型出图、图纸建模、模型渲染、机械动画或数值仿真。
- 「设置 → 工具与依赖」支持按工程类型筛选 15 项检测结果。内置 PDF 图纸分割、标准件索引和 DXF 读写。
- 安装时可选择程序目录。新增工具与下载缓存放在该目录下的 `tools` 文件夹，已有可用工具会跳过安装。
- 内置 MCP 连接服务。外部 AI 可查询本机工程软件状态，提交工程须在本机逐次确认。

### 安装与升级

1. 下载 EXE、同名 `.sha256` 文件及中文使用说明。安装包未附 Windows 发布者数字签名。请在下载目录用 PowerShell 核对 SHA-256，结果不一致时请勿运行。
2. 将程序安装到当前账户可写的独立目录。首次使用请在原电脑、原 Windows 账户导入授权。从 Pro 0.9.21 升级时请保留本机激活数据，已有授权和试用截止时间延续。
3. 模型服务需要联网并配置账户。请根据工作流另行安装并授权相应的工程软件。工程成果用于审阅，制造前请由工程人员复核。

```powershell
Get-FileHash .\Mechanical-Agent-Pro-0.9.22-x64-Setup.exe -Algorithm SHA256
```

SHA-256 为 `c7c8c67205b504fb61ab604cfd3390e74483be392ddb0c206a24f866829d0fa6`。

本标签只含发布说明。GitHub 自动生成的 Source code 压缩包不含商用版源码或安装程序。
