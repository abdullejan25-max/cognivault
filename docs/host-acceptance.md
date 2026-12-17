# 用户安装版的隔离客户端验收

在源码目录运行 `scripts/verify_user_hosts.py`，用独立解释器验证[用户安装版](installation.md)导出的启动参数。运行脚本需要项目的 Python 依赖。请传入可信的、已安装 CogniVault 的解释器绝对路径。脚本不会安装客户端，也不接受已有用户配置作为输入。

## Windows 示例

在 PowerShell 中把版本目录和可用的 CLI 路径替换为本机值。若没有某个客户端，省略它的参数。Codex 默认从 PATH 查找，也可显式传入 `--codex-cli`。

```powershell
$runtime = "$env:LOCALAPPDATA/CogniVault/user/versions/<版本目录>/Scripts/python.exe"
.venv/Scripts/python.exe scripts/verify_user_hosts.py --python $runtime `
  --hermes-cli "C:/path/to/hermes-venv/Scripts/hermes.exe" `
  --workbuddy-cli "C:/Program Files/WorkBuddy/resources/app.asar.unpacked/cli/bin/codebuddy" `
  --timeout 120
```

WorkBuddy 项使用安装包随附的 CodeBuddy 命令行脚本，需要 PATH 中的 Node.js。请勿传入桌面程序。Hermes 项使用独立的 [Hermes CLI](https://hermesagent.com/docs/user-guide/features/mcp)。如果运行的是临时安装的 CLI，请在验收记录中注明版本和来源。

此处的 Hermes 输出检查依据 [v1.0.2 发布提交](https://github.com/NousResearch/hermes-agent/commit/750c82d8c6ea29fe0d431cd71d4baef86692eb64)的 [mcp test 实现](https://github.com/NousResearch/hermes-agent/blob/v1.0.2/hermes_cli/mcp_config.py)。复测该版本时可使用官方源码、独立 Python 3.14 环境和 `uv sync --frozen --no-default-groups --extra mcp`。在该源码目录执行依赖同步，并将 `UV_PROJECT_ENVIRONMENT` 指向独立空目录。保留源码目录供该 CLI 使用。

## 如何读报告

脚本从当前工作树的 `src/cognivault` 计算 `expected_source_sha256`。任何一份配置启动的 Python 源码指纹与它不一致，该项 SDK 检查都会失败，即使包版本相同。检查以源码字节为准，跨平台换行差异也会造成不同。从 v0.14.0 开始，脚本还要求 `startup_code_sha256` 与 `expected_code_sha256` 匹配，用于核对 Python、两份工作流和 Harness 运行文件。模型和依赖不在检查范围内。需要兼容换行差异的日常版本核对见[离线比对](installation.md#离线比对)。

| JSON 字段 | 通过时实际观察到的结果 |
| --- | --- |
| `native.codex` | `codex mcp get cognivault --json` 读到已启用的 stdio 配置，解释器和参数逐项匹配。此命令只检查配置。 |
| `native.hermes` | `hermes mcp test cognivault` 报告 stdio 已连接，并列出 `health_report` 和 `search_documents`。 |
| `native.workbuddy` | 随附的 CodeBuddy 执行 `mcp get cognivault`，显示用户级 stdio 已连接，命令及参数匹配。 |
| `sdk` | Python MCP SDK 分别取三份配置的启动命令，完成初始化、工具发现与 `health_report`。工具都标记为只读，Study、History 与 Memory 均未配置。报告包含安装包版本、只读工具数及启动时 Python 源码的 SHA-256 指纹。 |

每个客户端单独使用新建的临时用户目录、启动工作目录和空白 profile。脚本用安装器生成配置，检查后端及权限，再将对应片段写入临时客户端目录。子进程仅继承必要系统变量，另设临时主目录和客户端目录。检查不需要登录、模型请求、聊天记录或业务查询。临时目录在检查结束后清理。这种目录隔离没有操作系统沙箱的安全保证，只能使用可信客户端。

默认每项检查限时 120 秒。正常输出为 JSON。退出码 0 表示六项检查都通过，1 表示有失败，2 表示缺少客户端入口且其余检查通过。无效参数也会触发命令行用法错误并返回 2，需结合 JSON 判断。客户端输出格式变化时可能需要核对对应的 CLI 解析器。

`desktop` 与 `agent` 固定标记为 `NOT_TESTED`。实际桌面会话加载、重启后保留、模型调用及已有资料访问都需另行核验。参阅 [Codex](codex-host-setup.md)、[Hermes](hermes-host-setup.md) 和 [WorkBuddy](workbuddy-host-setup.md) 的验收说明。请保留对应客户端的真实回执。

## 用 Codex 应用服务复测跨目录发现

使用前面的 `$runtime`，在装有 Codex CLI 的 Windows 开发环境运行以下命令。请选用已通过源码指纹核对的独立安装版。

```powershell
$env:CV_HOST_TEST_PYTHON = $runtime
$env:CV_CODEX_DISCOVERY = "1"
.venv/Scripts/python.exe -X utf8 -m pytest -q -s tests/test_codex_native_discovery.py
```

[独立测试](../tests/test_codex_native_discovery.py)使用临时主目录和空白只读配置，在两个不同的空目录各自启动一次 `codex app-server`，其中一个目录包含空格和中文。单独设置 `CV_CODEX_DISCOVERY` 时，通过 `mcpServerStatus/list` 获取工具，检查只读标记和两个进程的清单一致性。此项无需登录、创建会话或调用模型。

### 在临时会话里直接核对健康状态

若还要验证原生调用，在同一终端额外设置以下变量。两个开关可以同时使用，测试会分开报告结果。

```powershell
$env:CV_CODEX_NATIVE_HEALTH = "1"
.venv/Scripts/python.exe -X utf8 -m pytest -q -s tests/test_codex_native_discovery.py
```

每个进程使用 `thread/start` 建立一个只读的 `ephemeral` 临时会话。核对目录、临时标记和沙箱后，通过同一会话的工具清单检查权限，再用 `mcpServer/tool/call` 连续两次调用 `health_report`。两次返回的服务实例 ID 要相同，换目录重新启动后 ID 要改变。两边都要与当前源码指纹和包版本匹配，且 Study、History 和 Memory 都未接入。

此项不启动模型回合，不登录，不在真实桌面侧栏新建聊天。若客户端不支持临时会话或原生调用、返回错误或连接到旧构建，这项检查应失败。可单独运行工具发现来定位问题，但仅能证明清单可用。两项测试都无法证明真实桌面重启、用户账号中的新聊天或模型自动选择工具已通过验收。

### 用同一份合成笔记检验跨目录检索与引文回读

需要带语义依赖的用户安装版，以及[本地检索模型](semantic-study.md)的绝对路径。此项可以单独运行。

```powershell
$env:CV_HOST_TEST_PYTHON = $runtime
$env:CV_BGE_MODEL_DIR = "C:/path/to/bge-small-zh-v1.5"
$env:CV_CODEX_NATIVE_STUDY = "1"
.venv/Scripts/python.exe -X utf8 -m pytest -q -s tests/test_codex_native_discovery.py -k shared_study_after
```

测试先确认新生成的临时配置为空白且只读，再将其 Study 来源限定为两份合成笔记。目标笔记每次运行使用新文件名，正文固定，另一份笔记用作干扰。History 和 Memory 仍未接入。

两个目录下的 Codex 应用服务进程分别在临时会话里调用 `search_study`。每次都要返回同一个来源标识和完整的预期段落。随后用同一问题、返回的 `citation_key` 和一段引文调用 `check_study_quote`。预期为 `QUOTE_FOUND` 且 `support_status=needs_review`，即引文可回读，结论仍需核对。检索前后会分别调用一次 `health_report`，核对服务实例和源码指纹。

同一次测试还用 Python MCP SDK 分别按 Hermes、WorkBuddy 配置片段启动服务，核对只读工具清单，并对同一笔记重复上述调用。SDK 还会读取个人问答、错题两份工作流资源，逐字核对安装包与工作树的内容。这两项只验证配置片段与协议。没有运行两款客户端自身的搜索功能，也没有登录账号、发起聊天模型请求或接入私人笔记。
