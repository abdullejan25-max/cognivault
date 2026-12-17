# 安装 CogniVault

## 升级与版本核对（v0.14.0）

先确认 Codex 打开的是哪个项目。下载源码、更新 Git 分支、升级用户版和重启已打开的服务是四个独立操作。

- **项目版**使用当前项目目录下的源码。请在准备长期使用的新版目录运行 `install.cmd`，再从该目录新建会话。打开另一个仍有项目级注册的旧目录，仍可能启动旧代码。安装器不会覆盖其他目录的注册。
- **用户版**从要升级到的源码目录运行 `install-user.cmd`。安装器会保留它管理的 Codex 注册中上次选定的配置文件和只读限制。显式传入 `-ProfilePath` 可以更换配置。原文件丢失、安装期间客户端配置变化或代码检查失败时停止切换。使用 `-HostName none` 时不读取既有 Codex 注册来选择配置。
- 安装不会中断原会话。请在目标客户端新建会话并调用 `cognivault.health_report`。检查实际读到的版本和数据源状态。即使版本相同，不同会话也可能使用不同资料配置。

### 离线比对

用当前客户端已返回的健康报告作为输入。只需保留 `ok` 与 `runtime` 两个字段。以下示例假设已在本机将这两个字段保存到被 Git 忽略的 `var/health.json`。在目标新版源码目录运行，使用 Python 3.11 或更高版本。

```powershell
Get-Content -Raw var/health.json | python -I scripts/check_runtime.py
Get-Content -Raw var/health.json | python -I scripts/check_runtime.py --project "C:/path/to/opened-project"
```

- `MATCH`（退出码 0）表示报告中的包版本与运行代码指纹均匹配本地目标。比对涵盖 Python 源码、两份工作流和 Harness 运行文件，兼容 LF 与 CRLF 换行。该结果无法证明数据源相同或客户端已加载最新公开发行版。
- `VERSION_MISMATCH` 或 `CODE_MISMATCH`（退出码 1）表示包版本或代码不同。先检查打开的目录、客户端注册和旧会话，再决定是否重装。
- `UNVERIFIED`（退出码 2）表示报告缺失、格式异常或旧版本缺少新指纹。工具不会把配置中的 `gateway_version` 当成安装版本。

可选参数 `--project` 用于查找仍在启动旧源码的项目。工具只检查指定目录下受支持的 Codex 启动配置、项目元数据和包源码，不执行其中的命令，也不打开个人资料配置。`PROJECT_MATCHES_RUNNING_PYTHON` 表示 Python 字节指纹与该目录相同，`project_version` 来自该目录的项目元数据。这条线索不能独立证明进程从哪个路径启动，也不能把旧报告改判为新版通过。

## 跨目录使用

双击 `install-user.cmd`，或从源码目录用 PowerShell 7 执行以下命令。它安装独立的用户版，并在当前用户的 Codex 中注册只读服务。新会话可能在任何工作目录使用该服务。

```powershell
pwsh -NoProfile -File ./scripts/install.ps1 -NonInteractive -UserInstall
```

- 首次安装在 `%LOCALAPPDATA%\CogniVault\user` 创建独立的 `profile.toml`，只启用读取能力，默认没有个人数据源。重装保留此文件。要只安装并生成示例、不改 Codex 注册，在上面的命令后加 `-HostName none`。此选项保留先前的注册。
- 仅在允许所有相关会话读取资料后，才添加 `-ProfilePath` 并指定已配置的 TOML 文件绝对路径。运行时直接引用该文件，之后对资料路径的修改也会影响这些会话。安装器不会复制个人资料。即使指定配置允许写入，安装器生成的启动参数仍限制为只读。此限制只适用于该启动方式。项目级配置独立管理。
- 依赖与打包后的代码位于 `versions\<构建标识>`，客户端直接启动固定解释器，无需打开源码项目。安装器校验启动所需的依赖、包版本和源码指纹后再切换注册。升级时从新源码重新运行安装器。旧版本保留，已打开的聊天可能仍使用旧进程。
- 安装器只管理自己写入且内容未被改动的注册块。更改已有非空配置前会在旁边创建 `.bak` 备份。备份可能含客户端私有配置，请勿上传。有同名自定义服务或旧名 `study_system` 时会停止并保留原配置。
- 同目录的 `hermes.yaml` 和 `workbuddy.json` 是每次安装都会重新生成的示例，包含本机路径。按客户端要求合并服务条目，不要用示例覆盖客户端原配置。仅生成文件无法验证客户端实际加载。

需要试用[本地语义检索](semantic-study.md)时，可运行 `.\install-user.cmd -NonInteractive -HostName none -WithSemantic`。这个选项只为用户版添加推理依赖，保留已有客户端注册。模型文件、允许检索的笔记和启用方式需要单独配置。安装器检测到所选配置已使用 `backend = "semantic"` 时也会准备这些依赖。

开发者可以用[隔离客户端验收脚本](host-acceptance.md)检查三份示例的连接情况。它会分别记录命令行和协议检查结果。

在与源码无关的目录新建 Codex 会话，调用 `cognivault.health_report`。核对 `runtime.package_version`、`runtime.startup_source_sha256` 和数据源状态。`gateway_version` 来自配置文件，可能早于实际安装版本。重新启动后 `runtime.instance_id` 应变化。空白配置报告未接入数据源是预期行为。

要断开安装器管理的 Codex 用户级注册，在源码目录运行以下命令。保留个人配置、资料、运行环境和其他客户端的注册。

```powershell
uv run --no-project --python 3.11 -- python -I -X utf8 scripts/install_user.py --disconnect-codex
```

## Windows 新用户（项目级安装）

1. 从 GitHub 下载源码包，解压到自己准备长期使用的目录。
2. 双击根目录的 `install.cmd`，等待三个阶段完成。首次运行需联网下载软件依赖。
3. 在 Codex 中打开这个目录，确认信任项目，新建会话并发送：`调用 cognivault 的 health_report，检查当前配置状态。`

无需预先安装 Git、Python、uv，也无需编辑配置文件。安装入口优先使用 PowerShell 7；未安装时使用 Windows 内置 PowerShell 5.1 的兼容引导。入口采用当前进程的 execution policy 设置，不改变用户级设置。

安装器复用已有 uv；找不到时通过 [Astral 官方安装渠道](https://docs.astral.sh/uv/getting-started/installation/)安装固定的 uv 0.12.17 到当前用户工具目录，并禁止修改 PATH 与 shell profile。uv 自动准备 Python 3.11，项目依赖安装到当前源码目录的 `.venv`。Codex 的启动配置记录 uv 的绝对路径，因此刚安装完无需依赖客户端刷新 PATH。

配置和启动依赖这个源码目录。以后移动目录，可再次双击入口重新准备虚拟环境和刷新自有生成的 Codex 配置；如果原虚拟环境不能迁移，uv 将按项目需要重建。不要在安装完成后删除源码目录。

## 默认完成到哪一步

安装器生成被 Git 忽略的 `config.local.toml` 和 `.codex/config.toml`，默认仅开放 `read` 能力。默认 profile 为：

```toml
[gateway]
version = "0.8.0"

[study]
backend = "not_configured"

[history]
backend = "not_configured"

[assets]
backend = "not_configured"

[permissions]
capabilities = ["read"]
```

`health_report` 能检查 Gateway 配置；新安装的 Study 搜索、History 查询与错题保存尚未可用，未配置状态不会伪装成空查询成功。真实 Codex 会话能否加载 MCP，还取决于打开正确项目、确认信任及创建新会话。安装器不会自动修改项目信任。

## 按需接入自己的资料

- **学习搜索：** 按根目录 `config.example.toml` 的 Study/QMD 示例替换本地 profile 的 `[study]` 部分，指定自己的资料目录与受支持的 QMD 2.8.3、Node.js 和索引配置。该步骤适用于已经准备好这些组件的用户。安装器不自动扫描或索引个人目录。
- **聊天历史：** 按示例启用自己的 History 后端；导入需经正式 Gateway 操作，不会随安装自动发生。
- **文档与错题：** 配置自己的 Assets 后端；按用途明确添加 `ingest` 或 `write` 权限。原题与 Agent 分析仍分开保存。
- **OCR：** 按 README 的可选组件说明安装 Tesseract、语言数据和 Python extra。

仅在 Git 忽略的本地配置中填写这些位置，不提交到公开仓库。安装器不打开、创建、迁移或导入业务数据库，也不把原始资料复制进项目。

## 已有安装与重复运行

已有 `config.local.toml` 时，安装器仅检查 TOML 是否可解析，保留文件原始字节、数据位置和权限。它不以 TOML 解析成功来宣称对应后端健康。未知的 Codex 自定义配置也保留；冲突时停止并给出检查文件的位置。helper 精确识别的自有生成配置可刷新。

旧名 `chatgpt-study-system-v2` 的用户仍需遵守 README 的升级顺序。安装器仅同步本项目环境，不自动卸载其他环境中的旧包。

## 失败时

窗口会保留失败阶段与提示。网络恢复或文件权限问题解决后，可直接重新双击；已完成的依赖下载由 uv 缓存复用。

| 提示 | 处理 |
| --- | --- |
| 源码包不完整 | 解压完整源码包，确认根目录有 `uv.lock` 和 `src` |
| 准备 uv 或下载依赖失败 | 检查网络能否访问 Astral、GitHub 与配置的软件包源，再重试 |
| 无法处理本地配置 | 检查 `config.local.toml` 的 TOML 格式及写入权限 |
| Codex 配置未生成 | 检查并保留 `.codex/config.toml` 的自定义内容，参考 Codex setup 文档手动合并 |
| 实际会话找不到 cognivault | 确认打开的是安装目录、已信任项目，并启动新会话 |

安装步骤设有超时，失败返回非零退出码。不会为了继续安装而改用缺少依赖的运行方式。

## 其他客户端与自动化

在终端运行 `install.cmd -NonInteractive -HostName none`，安装器会输出可复制的本机 stdio MCP 启动参数。按客户端说明添加参数；不会覆盖 Hermes、WorkBuddy 的用户级、managed 或其他 MCP 配置。

自动化使用 `install.cmd -NonInteractive`，将这个参数放在最前面可避免关闭窗口前的等待。高级 PowerShell 参数 `-TimeoutSeconds` 控制依赖安装超时；`-ToolsDirectory` 可指定 uv 引导的绝对输出目录，用于便携软件部署或隔离验证。已有 PATH 中的 uv 仍优先复用。

macOS/Linux 按 README 的手动步骤安装。ChatGPT Web / Secure MCP Tunnel 仍按现有技术指南处理，安装器不配置账号或开启隧道。
