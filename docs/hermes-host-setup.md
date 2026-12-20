# 连接 Hermes

在实际使用的 Hermes 配置中合并 `mcp_servers.cognivault`，保留其他服务和已有设置。不同配置可能使用不同的 `HERMES_HOME`，请确认正在编辑的 `config.yaml` 属于目标会话。接入 CogniVault 无需更换模型或关闭 Hermes 自带的记忆。

## 选择启动方式

- **Windows 用户版**会生成 `%LOCALAPPDATA%\CogniVault\user\hermes.yaml`。复制其中的服务条目即可。它使用安装好的解释器，并通过 `--read-only` 限制权限。只想生成示例、保留 Codex 原有设置时，请按[跨目录使用](installation.md#跨目录使用)添加 `-HostName none`。
- **项目版**可用[安装器输出](installation.md#其他客户端与自动化)的命令、参数和环境。也可以直接指定装好 CogniVault 的解释器，下面是只读示例。把两个路径换成本机绝对路径。

```yaml
mcp_servers:
  cognivault:
    command: "C:/Example/CogniVault/.venv/Scripts/python.exe"
    args: ["-I", "-X", "utf8", "-m", "cognivault.transports.mcp_stdio", "--config", "C:/Example/CogniVault/config.local.toml", "--read-only"]
    enabled: true
    timeout: 90
    connect_timeout: 120
    sampling:
      enabled: false
```

以上直接启动已安装的包。更新源码后先[同步环境](installation.md#手动安装)。如原来用了旧包，按[升级说明](installation.md#从旧包升级)处理。安装器不会替你改写 Hermes 的配置。

## 验证连接

运行 `hermes mcp test cognivault` 检查服务发现，再在实际使用的新会话调用 `health_report`。核对 `runtime.package_version` 并试查一条已知的内容。命令行能连上时，已打开的桌面会话仍可能使用旧进程。

只读连接可以[接续复习计划](learning-review.md)，保存练习请使用单独授权的读写连接。读不到资料时检查配置和权限，不能改用文件工具直接打开数据库。

[Hermes MCP 指南](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp/) · [历史验收记录](p12-step3-hermes-checkpoint.md) · [隔离客户端验证](host-acceptance.md)
