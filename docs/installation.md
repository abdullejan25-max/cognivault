# 安装 CogniVault

在 Windows 上第一次用 Codex 接入，建议选**项目版**。如果已经装过旧版本，先看[升级与版本核对](#升级与版本核对)。

| 使用场景 | 入口 | 生效范围 |
| --- | --- | --- |
| 在一个项目中查资料，日后可能想保存错题 | [项目版](#项目版) `install.cmd` | 当前目录的 Codex 项目，默认只读 |
| 经常切换工作目录，只需查阅 | [用户版](#跨目录使用) `install-user.cmd` | 当前用户的 Codex，启动参数限制为只读 |
| 使用 Hermes、WorkBuddy 等客户端 | [生成启动参数](#其他客户端与自动化) | 由你选择要接入的客户端 |
| macOS、Linux 或自己管理 Python 环境 | [手动安装](#手动安装) | 由客户端配置决定 |

## 项目版

1. 从 [GitHub Releases](https://github.com/abdullejan25-max/cognivault/releases/latest) 下载 **cognivault-1.0.0.tar.gz**（可对照同版 SHA256SUMS 核验）或 **Source code (zip)** 并完整解压。保留这个目录，Codex 以后会从这里启动服务。
2. 双击根目录的 `install.cmd`。首次运行需要联网。安装器会准备 uv（Python 环境管理工具）、Python 3.11 和项目依赖，无需预装 Git。
3. 用 Codex 打开这个目录，确认信任项目，新建会话，发送下面这句话。

> 请调用 cognivault 的 health_report，告诉我 runtime.package_version 是多少，哪些资料已经接入了。

新安装时，返回的 `study.configured` 为 `false`、`history.status` 为 `not_configured` 都很正常。收到报告说明当前会话能调用服务。它不检查每一份资料，也不验证复习功能。例如，已配置的 Memory 会显示 `not_checked`。

安装器在项目目录生成两个本地文件，Git 默认忽略它们。

- `.codex/config.toml` 告诉 Codex 如何启动服务。它记录了本机的绝对路径，换目录后请重新运行安装器。
- `config.local.toml` 决定可以访问哪些资料、允许哪些操作。首次生成时只有 `read` 权限，没有个人数据源。已有文件会保留原内容和权限。

## 试搜一条笔记

这个例子用一条虚构的笔记试跑项目版。它会在本机新建文档库并写入一条记录，不用准备教材索引或安装模型。

1. 在仓库外新建一个空目录和其中的 `assets` 子目录，例如 `C:/Example/CogniVaultDemo/assets`。如果已有资料配置，请在另一个全新的项目目录里试用，保留原配置。
2. 在新项目的 `config.local.toml` 里**替换**已有的 `[assets]` 和 `[permissions]` 两节，保留其他部分。用自己的绝对路径替换示例路径。这里的 `ingest` 允许导入资料。

```toml
[assets]
backend = "sqlite"
root = "C:/Example/CogniVaultDemo/assets"
database = "C:/Example/CogniVaultDemo/documents.db"

[permissions]
capabilities = ["read", "ingest"]
```

3. 让客户端重新启动服务，新开会话，依次发送以下两条消息。

> 请用 cognivault 的 ingest_documents 导入一条纯文本笔记，标题是“传送带练习”，正文是“传送带向右运动，滑块刚放上去时相对地面静止。” 用 UTF-8 编码。

> 用 search_learning 只查文档（documents），搜索“滑块”。用 fetch_document_page 回读命中的那一页，给我原句和页码。

能从第 1 页读回这句话，就验证了导入、检索和原文读取。只想继续查阅时，把 `capabilities` 改回 `["read"]`，重新启动服务。旧进程可能仍保留原权限。

## 接入自己的资料

请在本地配置中只开启需要的来源。按[配置示例](../config.example.toml)替换相应小节，填写自己的绝对路径。每次修改后重新启动对应服务，用已知题目或原句试查。更完整的权限说明见[资料与隐私](privacy-boundary.md)。

| 想做什么 | 需要准备什么 |
| --- | --- |
| 查已导入的 PDF 和错题 | `[assets]` 指向原件目录和文档库。查询用 `read`。导入新文件用 `ingest`，登记题目和保存解析用 `write` |
| 看复习计划、登记一次重做 | 在错题库之外，配置单独的 `[memory]` 数据库。已有库沿用原路径。新库先按[首次初始化说明](native-memory-deployment.md)通过管理连接执行 `initialize_memory`。查看需要 `read`，保存需要 `read` 和 `write`。参见[复习示例](learning-review.md) |
| 搜索教材和笔记 | 使用 `[study]` 和 `[study.qmd_runtime]`，另备 Node.js、QMD 2.8.3、`studyvault` 集合及其配置和索引。也可以为少量指定笔记单独配置[本地语义检索](semantic-study.md)。同一配置只选一种 |
| 查以前的对话 | 单独配置 `[history]`。新库通过管理员工具 `initialize_history` 初始化。按[历史导入](history-source-ingestion.md)登记来源，需要时再[整理成对话](history-normalization.md)。安装器不会自动读取聊天记录 |

扫描件上的文字识别（OCR）需要 Tesseract、相应的语言数据和可选的 Python 依赖。先查看[组件许可说明](license-audit.md)，再在项目根目录执行下列命令。如还要用语义检索，同一次同步加上 `--extra semantic`。

```shell
uv sync --locked --project . --no-editable --link-mode copy --extra pdf-ocr
```

## 跨目录使用

双击 `install-user.cmd`，或从源码目录用 PowerShell 7 执行以下命令。它安装独立的用户版，并在当前用户的 Codex 中注册只读服务。新会话可能在任何工作目录使用该服务。

```powershell
pwsh -NoProfile -File ./scripts/install.ps1 -NonInteractive -UserInstall
```

- 首次安装在 `%LOCALAPPDATA%\CogniVault\user` 创建独立的 `profile.toml`，只启用读取能力，默认没有个人数据源。重装保留此文件。要只安装并生成示例、不改 Codex 注册，在上面的命令后加 `-HostName none`。此选项保留先前的注册。
- 仅在允许所有相关会话读取资料后，才添加 `-ProfilePath` 并指定已配置的 TOML 文件绝对路径。运行时直接引用该文件，之后对资料路径的修改也会影响这些会话。安装器不会复制个人资料。所选配置必须包含 `read`。即使它同时允许写入，安装器生成的启动参数仍限制为只读。此限制只适用于该启动方式。项目级配置独立管理。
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

## 手动安装

准备 Python 3.11 或更高版本和 [uv](https://docs.astral.sh/uv/)。如果装过 `chatgpt-study-system-v2`，先按[旧包升级步骤](#从旧包升级)处理。在完整源码的根目录执行以下命令，更新源码或依赖后重新执行第一行。

```shell
uv sync --locked --project . --no-editable --link-mode copy
uv run --no-sync python scripts/setup_local.py --uv "/absolute/path/to/uv" --host none
```

直接安装发行 wheel 时，可在独立虚拟环境中运行 `uv pip install --link-mode copy ./cognivault-1.0.0-py3-none-any.whl`。硬链接可能使启动指纹为空。若已使用硬链接安装，重装时加 `--reinstall-package cognivault --link-mode copy`。wheel 不包含源码安装脚本。

把 `/absolute/path/to/uv` 换成可执行文件的绝对路径。macOS 或 Linux 可用 `command -v uv` 查询，PowerShell 可用 `(Get-Command uv -CommandType Application).Source`。第二行会生成或保留 `config.local.toml`，并打印客户端启动参数。如果要生成 Codex 项目配置，把 `--host none` 换成 `--host codex`。新生成的空白配置没有个人资料，接下来按[接入自己的资料](#接入自己的资料)选择来源。

## 升级与版本核对

从 v0.14.0 升至 v1.0.0 无需数据库迁移。先按[升级前与回退](compatibility.md#升级前与回退)确认备份，保留原配置和旧环境。

先确认 Codex 打开的是哪个项目。下载源码、更新 Git 分支、升级用户版和重启已打开的服务是四个独立操作。

- **项目版**使用当前项目目录下的源码。请在准备长期使用的新版目录运行 `install.cmd`，再从该目录新建会话。打开另一个仍有项目级注册的旧目录，仍可能启动旧代码。安装器不会覆盖其他目录的注册。
- **用户版**从要升级到的源码目录运行 `install-user.cmd`。安装器会保留它管理的 Codex 注册中上次选定的配置文件和只读限制。显式传入 `-ProfilePath` 可以更换配置。新版解释器会按只读模式加载该配置。原文件丢失、配置解析失败、安装期间客户端配置变化或代码检查失败时停止切换。此检查无法证明每一份资料都可读。使用 `-HostName none` 时不读取既有 Codex 注册来选择配置。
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

### 已有安装与重复运行

项目版只检查已有 `config.local.toml` 的 TOML 格式，保留原始内容。换用新解压的目录时，安装器不会到旧目录找配置。请先备份并核对数据位置和权限，再把需要的本地配置带到新目录。让安装器重新生成包含路径的 Codex 配置。遇到无法识别的自定义配置时，安装器会停止并保留文件。

## 从旧包升级

以下步骤仅适用于曾安装 `chatgpt-study-system-v2` 的环境。建议使用新环境。沿用旧环境时，先卸载旧包，再安装 `cognivault`。Windows 项目环境示例如下。

```powershell
uv pip uninstall --python .venv/Scripts/python.exe chatgpt-study-system-v2
uv sync --locked --project . --no-editable --link-mode copy
```

两个包共用旧版启动入口和 `study-migrate` 命令。如果先装新包再删旧包，会连带删掉这些文件。可运行 `uv sync --locked --project . --no-editable --link-mode copy --reinstall-package cognivault` 恢复。

将客户端注册名改为 `cognivault`，启动模块改为 `cognivault.transports.mcp_stdio`，保留原数据路径和权限。Codex 项目配置生成器可迁移它能精确识别的旧注册。自定义配置、Hermes 和 WorkBuddy 需要手动更新。旧模块 `chatgpt_study_system.transports.mcp_stdio` 仅保留启动兼容性，其他旧 Python 接口已停止支持。

## 失败时

Windows 安装入口优先使用 PowerShell 7，未安装时使用 Windows 内置的 5.1 兼容引导。它优先复用已有 uv，否则从 [Astral](https://docs.astral.sh/uv/getting-started/installation/) 安装 uv 0.12.17，不改 PATH。若终端找不到 uv，可使用生成的 Codex 配置中记录的可执行文件绝对路径。

窗口会保留失败阶段与提示。网络恢复或文件权限问题解决后，可直接重新双击；已完成的依赖下载由 uv 缓存复用。

| 提示 | 处理 |
| --- | --- |
| 源码包不完整 | 解压完整源码包，确认根目录有 `uv.lock` 和 `src` |
| 准备 uv 或下载依赖失败 | 检查网络能否访问 Astral、GitHub 与配置的软件包源，再重试 |
| 无法处理本地配置 | 检查 `config.local.toml` 的 TOML 格式及写入权限 |
| Codex 配置未生成 | 检查并保留 `.codex/config.toml` 的自定义内容，参考 [Codex 接入说明](codex-host-setup.md)手动合并 |
| 实际会话找不到 cognivault | 确认打开的是安装目录、已信任项目，并启动新会话 |

安装步骤设有超时，失败返回非零退出码。不会为了继续安装而改用缺少依赖的运行方式。

## 其他客户端与自动化

在项目根目录用 PowerShell 运行 `.\install.cmd -NonInteractive -HostName none`，安装器会输出可复制的本机 stdio MCP 启动参数。这一步不会覆盖 Hermes 或 WorkBuddy 的配置。

自动化使用 `.\install.cmd -NonInteractive`，将这个参数放在最前面可避免关闭窗口前的等待。高级 PowerShell 参数 `-TimeoutSeconds` 控制依赖安装超时；`-ToolsDirectory` 可指定 uv 引导的绝对输出目录，用于便携软件部署或隔离验证。已有 PATH 中的 uv 仍优先复用。

MCP 是客户端调用外部工具的协议。CogniVault 提供本机标准输入输出（stdio）连接，由客户端启动服务。请将生成的命令和参数填入 [Hermes](hermes-host-setup.md)、[WorkBuddy](workbuddy-host-setup.md) 或其他支持 stdio 的客户端。项目版的典型启动命令如下。

```text
uv run --no-sync --project <repository-path> python -m cognivault.transports.mcp_stdio --config <absolute-config-path>
```

`--no-sync` 跳过依赖安装，请先完成上面的环境准备。安装器不提供 HTTP 服务，也不会连接 ChatGPT 网页版或开启隧道。
