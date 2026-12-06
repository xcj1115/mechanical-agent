# Mechanical Agent MCP

仓库根目录的 `mcp_desktop_server.py` 提供 Windows 本地 Model Context Protocol 服务，通过标准输入和输出（stdio）与客户端通信。在与 SolidWorks、AutoCAD 相同的用户桌面和权限下运行。

## 安装与连接

在源码仓库根目录运行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
```

将下面的配置合入支持 `mcpServers` 的客户端，把两个示例路径改为本机仓库的绝对路径：

```json
{
  "mcpServers": {
    "mechanical-agent": {
      "command": "C:/path/to/mechanical-agent/.venv/Scripts/python.exe",
      "args": ["C:/path/to/mechanical-agent/mcp_desktop_server.py"]
    }
  }
}
```

重启客户端后，先调用 `cad_desktop_status`，可传入 `{"include_windows": false}` 检查 CAD 连接。

| 工具 | 功能 |
| --- | --- |
| `cad_desktop_status` | 查询桌面会话、SolidWorks 和 AutoCAD 连接状态，可选择列出可见窗口 |
| `desktop_screenshot` | 将当前桌面或指定可见窗口保存为 PNG |
| `desktop_window_action` | 聚焦、恢复、最小化或关闭指定窗口 |
| `mechanical_agent_run_job` | 执行 `cad_to_sw` 或 `sw_to_cad`，支持本地执行与模型协作 |
| `mechanical_agent_build_plan` | 读取已审核的建模执行记录并生成原生零件 |
| `mechanical_agent_run_smoke` | 执行桌面冒烟测试，需要 Node.js 和已安装的桌面项目依赖 |

运行 CAD 任务时使用绝对路径。可先将 `mode` 设为 `local`，以 `tests/fixtures/plate.dxf` 作为建模输入，并指定单独的输出目录。模型协作使用 Mechanical Agent 的本机模型配置。

MCP 从源码启动。客户端可以在当前用户权限下截图、操作窗口和运行 CAD 任务，请仅向信任的本地客户端启用。
