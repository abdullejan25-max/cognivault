# 连接 WorkBuddy

在 WorkBuddy 的 MCP 配置中添加本机 stdio 服务，名称为 `cognivault`。请先备份原配置，仅合并这个服务条目。安装器不会改写 WorkBuddy 的用户配置或托管配置。

## 选择启动方式

- **Windows 用户版**在 `%LOCALAPPDATA%\CogniVault\user\workbuddy.json` 生成只读示例。若不想同时注册到 Codex，按[跨目录使用](installation.md#跨目录使用)添加 `-HostName none`。
- **项目版**可以使用[安装器输出](installation.md#其他客户端与自动化)的命令、参数和环境，或直接指定装好 CogniVault 的解释器。下面的示例使用已安装的包和只读启动参数，请替换两处绝对路径。

```json
{
  "mcpServers": {
    "cognivault": {
      "command": "C:/Example/CogniVault/.venv/Scripts/python.exe",
      "args": ["-I", "-X", "utf8", "-m", "cognivault.transports.mcp_stdio", "--config", "C:/Example/CogniVault/config.local.toml", "--read-only"]
    }
  }
}
```

更新源码后请[同步环境](installation.md#手动安装)。如使用旧包，先看[升级说明](installation.md#从旧包升级)。项目里的 Codex 配置生成器不会迁移 WorkBuddy 设置。

## 验证连接

重新加载配置，在新会话调用 `health_report`，查看 `runtime.package_version`。再用一条已接入的原句试搜，回读原文。若无法使用工具，检查是否有同名服务、托管设置或仍在运行的旧进程。其他客户端的测试结果不能证明 WorkBuddy 已经加载配置。

只读连接可以[接续复习计划](learning-review.md)，保存练习请使用单独授权的读写连接。处理错题时读取 `study-workflow://wrong-answer`。历史测试别名 `study_system_p12_isolated` 和 `study_system_p12_crossagent` 仅用于隔离环境，不能指向正式资料。

[WorkBuddy 历史验收](p12-step2-workbuddy-checkpoint.md) · [跨客户端历史验收](p12-step4-cross-agent-checkpoint.md) · [隔离客户端验证](host-acceptance.md)
