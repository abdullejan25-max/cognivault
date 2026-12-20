# 连接 Codex Desktop

第一次用 Windows 项目版，请按[安装说明](installation.md#项目版)双击 `install.cmd`。经常切换项目且只需查阅时，可以选择[用户级只读安装](installation.md#跨目录使用)。下面说明项目版的配置和排查方法。

## 两个配置文件分别管什么

| 文件 | 用途 |
| --- | --- |
| 项目根目录的 `config.local.toml` | Gateway 的资料位置和权限。首次安装默认只读，尚未接入个人资料 |
| 项目下的 `.codex/config.toml` | Codex 启动本地服务所需的命令、工作目录和绝对路径。注册名为 `cognivault` |

两个文件都被 Git 忽略。复制源码、克隆仓库或新建工作树时，它们不会跟过来。在准备使用的目录重新运行安装器。如果改用手动方式，请按[手动安装](installation.md#手动安装)生成配置。

## 确认当前会话已连接

1. 在 Codex Desktop 打开安装目录，确认信任该项目，创建新会话。安装器不会自动授予信任。
2. 在新会话要求调用 `cognivault` 的 `health_report`，检查 `runtime.package_version`。如果与预期不同，先[比对运行代码](installation.md#离线比对)。
3. 选择一条已知资料试搜并回读原文。没有资料时可先用[虚构笔记](installation.md#试搜一条笔记)试验。处理错题时，若列出资源失败，可直接读取 `study-workflow://wrong-answer`。

看到 `unknown MCP server` 时先核对项目路径、信任状态和实际会话。如果终端能启动服务而桌面会话找不到工具，请检查客户端加载的配置和进程，保留错误信息。一次命令行测试只能证明那次调用的结果。

## 手动维护项目配置

- `python .codex/setup_mcp.py` 要求已有可读取的本地 TOML 文件并能找到 uv。它按[模板](../.codex/config.example.toml)生成配置。安装器会额外传入 uv 的绝对路径，让客户端无需等待 PATH 更新。
- 启动配置使用 `uv run --no-sync` 和指向当前项目 `src` 的 `PYTHONPATH`。更换源码或依赖后重新运行安装器，或运行 `uv sync --locked --project . --no-editable`。开发测试时加上 `--extra dev`，需要的可选组件请一起指定。
- [从旧包升级](installation.md#从旧包升级)时，生成器只替换能精确识别的旧配置。遇到手工修改、额外服务、旧名和新名并存等情况时会停止。先备份，再手动合并，保留原有数据位置、权限和其他服务。

[历史 Desktop 调查](v0.9.0-desktop-mcp.md)记录了旧版本客户端的加载行为。以下为隔离验收方法，普通使用无需执行。

## Isolated Desktop acceptance

From the installed development environment, run `python scripts/prepare_desktop_acceptance.py --root <empty-directory-outside-Git>` to prepare invented data and separate writer/reader projects. Existing nonempty directories are refused, preserving earlier evidence. The generated `DESKTOP-ACCEPTANCE.md` explains project trust and all six Gates; preparation and SDK preflight remain distinct from real Desktop receipts.

Open each exact writer/reader folder, trust it if prompted, and create a new **Local** task. Submit the whole `prompts/00-mcp-startup.txt` before checking `/mcp`. This diagnostic permits only one `cognivault_synthetic.health_report` call; unavailable tools must stop it. Opening or trusting a folder alone does not establish that a new task loaded its configuration. The diagnostic is separate from the six acceptance Gates.

The Desktop build inspected on 2026-10-11 queried `/mcp` by Host, without a task ID or working directory, and cached that status for five minutes. Its MCP settings read configuration for the selected local project. These are different contexts: an old Host status entry does not prove a new project's startup failed. Use the new task's actual available tools and native call receipt to establish loading; preserve an actual startup error if one occurs. This observed UI behavior is version-specific.

Synthetic configs explicitly enable `cognivault_synthetic` and disable the known `cognivault` and `study_system` stdio registrations, with all three launch definitions pointing at the isolated profile. Global configuration and Host trust are untouched. This protects the checked stdio configuration; it is not a universal override for arbitrary aliases or higher-priority flags. A conflicting inherited HTTP `url` can make the Host reject a stdio config before startup. Report that conflict and preserve configuration evidence rather than altering a production registration to make the test run.

For a CLI-only configuration diagnosis, run `codex mcp get cognivault_synthetic --json` with the shell's actual working directory set to the exact synthetic project. In the inspected CLI build, passing global `-C` from another directory did not select that project's configuration for the `mcp` subcommand. Configuration output is not Desktop acceptance, and a temporary trust override is not evidence that Desktop trusted the project.

Copy each generated `prompts/*.txt` file in full as one Desktop message. Revision, reader permission checks and restart reads carry the same complete `memory_id`, `subject` and `predicate`, also recorded in `acceptance-manifest.json`. For a revision, fetch that exact ID, check its identity, and pass the returned `target_guard` unchanged. An incomplete ID must stop a write; matching a source reference is insufficient to choose another target because several facts can share one source. Read-only `fetch_memory_request` checks the idempotency receipt without replaying a write.

Record actual tool arguments/results and task IDs. A reader with no discoverable write tool proves discovery isolation, while `PERMISSION_DENIED` proves an attempted call was rejected; report the observed case. New conversations alone do not prove an application restart. If Desktop cannot legally be restarted automatically, preserve that Gate as BLOCKED for one focused manual action. Never relabel CLI or SDK results as Desktop acceptance.
