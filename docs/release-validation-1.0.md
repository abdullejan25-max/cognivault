# v1.0.0 发行验收

Windows、Python 3.11、两个独立安装的 wheel，所有输入均为虚构资料。旧包来自 [v0.14.0 Release](https://github.com/abdullejan25-max/cognivault/releases/tag/v0.14.0)，SHA-256 为 `e7bd2a948f4fd142c67fd22701c5a31cd242888fa36d3ede89819b697f5cd6b6`。新版运行代码指纹为 `894c52a6003f2612ed2a2d41a940809c818b684af10d05ebb5cc4dc645f659e9`。发行文件摘要见 Release 中的 `SHA256SUMS`。

## 接口、资料和恢复

- 用旧 wheel 在启用语义、历史、文档、Memory 和恢复的合成配置下导出 65 个管理连接工具和 42 个只读工具。逐项比较名称、输入输出模式及读写、破坏性和外部访问标记，另核对工作流、资源模板和提示入口。[回归测试](../tests/test_public_contract.py)在进程内通过 MCP SDK 比对，未覆盖所有输入组合或每个响应的全部字段。
- [发行包测试](../tests/test_release_journey.py)通过独立 stdio 进程验证两条路径。分别用新版和旧版初始化独立环境，接入虚构历史和文档、检索并回读原页、登记错题和解析、只显示重做题干、按虚构学习者明确要求登记练习并独立回读。切换到新版只读进程后写入被拒，解析和练习一致。相同请求重放未重复计数。新版追加第二次记录后，原版本只读进程能回读两次记录。
- 两条路径都在首次登记后创建快照，新版执行隔离恢复，核对 Memory 完整性和错题解析版本。范围包括合成 History、文档、错题、Memory 和配置。没有 Study、QMD、迁移账本或真实个人资料。第一次仅初始化空历史库时未满足快照所需的规范化历史校验，后续使用已导入和规范化的合成记录。
- 两个源码发行包在同一临时用户目录依次运行用户安装器，升级后保留自定义配置引用和只读参数，两个解释器仍可启动。用户安装器在注册前使用目标解释器按只读模式加载配置，错误配置不得切换原注册。使用 uv 直接安装 wheel 时，默认硬链接可能让代码指纹为空。使用 `--link-mode copy` 后重新核验，三份配置的版本和双指纹均匹配。

## 重启与交接

每个客户端使用隔离的临时主目录。复用同一注册，分别从普通目录和含中文、空格的目录启动新进程。两次之间由独立测试写入端明确追加一次练习。按同一份交接参数重新读取，核对选题版本和七天次数均从 1 变为 2。

| 客户端 | 原生验证 | 其他验证 |
| --- | --- | --- |
| Codex CLI 0.179.0-alpha.5.1 | 两次读取注册，应用服务在两个临时只读会话中直接调用健康检查、复习计划，读取到更新 | 独立 MCP SDK 核验只读工具和版本 |
| Hermes Agent（本机安装，CLI 未返回明确版号） | 两次 `mcp test` 连接并发现工具。另用两次独立 Hermes Python 进程经 `discover_mcp_tools` 和 `registry.dispatch` 调用复习计划，核对同一题号和两次进度 | 导出配置经 SDK 复核 |
| WorkBuddy 随附 CodeBuddy CLI 2.156.0 | 两次 `mcp get` 报告用户级 stdio 已连接并匹配启动参数 | 进度由 SDK 使用导出配置读取。未证实 WorkBuddy 自身发起复习调用 |

未登录桌面账号，未验证日常桌面聊天、自动选用工具或桌面程序重启。DeepSeek Harness 仅有[上一版记录](releases/v0.14.0.md)。没有修改在用客户端注册。

## 本地语义检索

用同一固定版本 BGE 模型运行两个 wheel。命中要求有答案时首条主结果指向预设文件。误报指缺少依据时返回任一主结果。`related` 线索不计入两者。每次最多五条主结果，执行错误均为零。

| 合成题 | 0.14.0 命中 | 1.0.0 命中 | 0.14.0 误报 | 1.0.0 误报 |
| --- | ---: | ---: | ---: | ---: |
| 旧八组总计 | 81/119 | 81/119 | 44/93 | 33/93 |
| 其中 pilot | 10/16 | 10/16 | 14/16 | 7/16 |
| 其中 sealed | 13/16 | 13/16 | 10/16 | 10/16 |
| 新增 release | 16/16 | 16/16 | 15/16 | 5/16 |

[新增题](../tests/fixtures/retrieval/semantic-release.json)在规则修改前固定，未用于逐题调参。新题与旧题无重复问句，由同一开发者编写和评估，缺少外部盲评。新题主要考察同主题下的条件变化。新版在 16 道无答案题中仍给出 11 条线索，另有 5 道误报，涉及浸泡前后、鸟类、人数子集、水位和票种。原题中 sealed 组也未改善。不能据此推断真实资料正确率，或把原句存在当作答案有依据。现在所有题目均公开，仅供回归。

## 复测

按[语义评测说明](semantic-study.md)准备模型。分别在独立环境用 `--link-mode copy` 安装带 semantic 依赖的 wheel。普通评测脚本优先加载工作树源码。比较发行包请使用下方专用入口，它会核对实际加载位置、版本和运行指纹，再运行九组题。运行下面的测试时使用带开发依赖的源码环境。仅指定可信的独立解释器和客户端程序。

```powershell
$env:CV_HOST_TEST_PYTHON = "C:/Example/current/Scripts/python.exe"
$env:CV_PREVIOUS_PYTHON = "C:/Example/previous/Scripts/python.exe"
$model = "C:/Example/models/bge-small-zh-v1.5"
& $env:CV_PREVIOUS_PYTHON -I scripts/evaluate_installed_semantic.py --version 0.14.0 --model-dir $model
& $env:CV_HOST_TEST_PYTHON -I scripts/evaluate_installed_semantic.py --version 1.0.0 --model-dir $model
.venv/Scripts/python.exe -m pytest -q tests/test_public_contract.py tests/test_release_journey.py -k "not native_restart"
```

跨目录复测另设 `CV_NATIVE_RESTART=1`、`CV_HERMES_CLI` 与 `CV_WORKBUDDY_CLI`，使用[原生命令行路径](host-acceptance.md)，改用 `-k native_restart`。该测试覆盖表中 CLI、Codex 应用服务和 SDK 路径。Hermes 内部 Python 调用为单独的本机实验。
