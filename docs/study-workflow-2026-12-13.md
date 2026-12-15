# v0.10 开发记录 · 学习检索与引文复核

本轮把一次学习问题的检索、换词补检和原文回读接到同一套 Python 流程。客户端提供判断题意的函数和已有连接。包版本仍为 0.9.1，语义检索默认关闭。未改实际客户端注册，未发布。

## 如何调用

只查教材时，调用 [review_study](../src/cognivault/orchestration/study_review.py)。需要同时了解学习历史或目标时，调用 [ThreeDomainRetrievalHandler.review_study](../src/cognivault/orchestration/domains.py)。两个入口共用同一段复核逻辑。

```python
from cognivault.orchestration.domains import MCPGatewayPort, ThreeDomainRetrievalHandler, review_study


async def study_only(existing_session, question, reviewer):
    return await review_study(MCPGatewayPort(existing_session), question, reviewer, limit=3)


async def with_context(existing_session, task, reviewer):
    handler = ThreeDomainRetrievalHandler(MCPGatewayPort(existing_session))
    return await handler.review_study(task, reviewer)
```

三域入口要求任务具备 `read`，在 `task.inputs["queries"]` 中明确提供 `study`。可以用 `task.inputs["question"]` 单独传原题，省略时使用 Study 检索词。三域首轮复用 `retrieve_evidence`，保留原有 `status`、`domains` 和 `evidence`，复核结果放在独立的 `study_review` 中。补检只查 Study，不重查 History 和 Memory，不把新来源塞回首轮结果。原有 `prepare / validate / commit / verify` 及 `selected_refs`、`notes` 仍可单独使用。选中了来源也不能推断已核对引文。

### 助手负责什么

应用提供一个可信的异步函数 `reviewer(packet)`。每次收到原题 `question`、当前检索词 `query`、主结果 `results`、是否可补检 `can_refine` 和不可信内容标记。直接搜索有时还会提供 `related` 线索。三域入口只提取教材候选，不把其他域的正文交给回调。流程本身不调用模型。回调在应用进程运行，应用负责控制它可以看到和外发的内容。

| 对原题的判断 | 回调返回值 | 流程动作 |
| --- | --- | --- |
| 还需换词 | `{"refinement": "样本一"}` | 至多补检一次。关键词须不同且不超过 50 字符。仍按原题评审 |
| 找到直接相关的连续原句 | `{"citation_key": row["citation_key"], "quote": "质量是三克"}` | 用本轮实际检索词和标识回读原文，核对来源与片段 |
| 条件缺失或无法判断 | `None`，也可对有效候选返回空值 `quote=None` | 停止，不引用 |

例如，问的是样本一的质量，原文只说样本二重三克，助手应放弃引用。即使“三克”确实存在，回读也无法判断样本是否正确。回调不能通过返回工具名、路径或权限来改变流程。

### 如何解读结果

- `QUOTE_FOUND` 仅表示连续引文仍在同一公开片段中。结果带有 `source_id`、`citation_key`、`query`、`quote` 和 `support_status=needs_review`。助手仍要核对对象、条件、时间和推导。
- `CANDIDATE_MISSING` 表示原候选已不在重新检索的窗口内。`QUOTE_MISMATCH` 表示不能确认该引文。两者均不返回可用引文。绑定范围是查询、相对来源和脱敏后的展示片段，片段以外的文件变化可能不影响标识。
- `INSUFFICIENT_EVIDENCE` 表示放弃引用或补检次数用尽。QMD 普通结果没有引文标识，线索也不能作为引文。没有检索到依据时不能断言事实不存在。
- `PARTIAL` 和 `UNAVAILABLE` 保留资料不全或不可用的信息。三域中若仅其他后端失败，可以同时看到首轮整体 `PARTIAL` 和教材单句 `QUOTE_FOUND`。直接调用的权限拒绝、输入错误、回读时文件不可用及响应异常通过 `GatewayError` 返回，不用旧片段兜底。
- `searches` 统计首轮及补检轮数，最多为 2。另有至多一次引文回读。Gateway 自身的有界关键词改写仍生效。所有复核结果均标记 `answer_generated=False`。

## 实现与兼容性

[端口](../src/cognivault/orchestration/ports.py)沿用已有的进程内 Gateway 和已连接的 MCP 会话。两条路径共用允许的操作及返回字段检查，原 `domains` 导入路径继续可用。只有 MCP 适配器解析协议的成功、错误和具名返回结构。没有增加 MCP 工具或后台进程。

[Study 服务](../src/cognivault/study_service.py)统一判断后端是否支持引文核对，负责查询约束、来源检查、脱敏、生成标识和重新检索。[三域汇总](../src/cognivault/evidence.py)保留上游截断标记。[MCP 证据工具](../src/cognivault/transports/evidence_tools.py)复用已有工具声明检查参数形状。Study 参数内容由 Gateway 授权后交给服务检查。旧三域收据按最新证据重新生成并比较，改写完整性标志或添加未经执行的复核结论会导致验证失败。

## 隔离验收

所有笔记、题目、历史和记忆均为合成资料。使用 Windows、PowerShell 7、Python 3.11。开发工作树和离线安装版的 Python 源码指纹一致，为 `7f9d7c45d38af42deac14b4e30db594b701d61e3125555ce89720c7e700df4ef`。

### 新流程与原有评测逐题对照

依据[上一轮记录](study-review-2026-12-13.md#复测)的候选序号和关键词，复用原评审决定。先用原评测脚本生成候选并绑定原题、引文标识和片段，再分别在进程内及独立安装版的只读 MCP 标准输入输出进程中运行新流程。使用本地 BGE 模型，首轮和补检均取一条主结果。先比对每次展示的候选、补检次数、两路完整返回值，再对照目标来源。

| 题组 | 两路一致 | 换词补检 | 有答案且引文回读到目标来源 | 资料不足且未返回引文 |
| --- | ---: | ---: | ---: | ---: |
| pilot | 32/32 | 8 | 16/16 | 16/16 |
| sealed | 32/32 | 9 | 16/16 | 16/16 |

这些结果衡量固定决策在两条调用路径上的重放一致性。没有新做盲评，没有测真实学习库的准确率。回调选择了不恰当的原句时，原句仍可能通过文字核对。

### 权限、错误和兼容性

- [进程内与正式 MCP 服务的对照测试](../tests/test_study_workflow.py)用固定向量控制候选分数，通过官方 SDK 的内存连接检查协议。覆盖更换片段但保留原句、错误引文、资料删除、撤销读取权限、伪造标识、错误来源、异常状态、耗尽补检次数、无候选及部分来源不可用。
- [独立标准输入输出进程](../tests/test_study_semantic.py)用本地模型核对引文，改写同名文件后即使还含“边角边”，旧标识也返回 `CANDIDATE_MISSING`。只读进程拒绝 Memory 写入。
- [旧端口对照](../tests/test_orchestration_domains.py)覆盖全部允许的操作。另测空白只读 Gateway 可发现 18 个工具，配置语义后端后为 19 个，差异仅为 `check_study_quote`。
- [客户端回归](../tests/test_codex_native_discovery.py)使用临时用户目录和两个独立的 Codex 应用服务进程。工具发现、重启后健康检查和同一合成笔记的检索与回读通过。Hermes 和 WorkBuddy 只验证其启动参数配合 MCP SDK。未验证真实桌面会话自主调用新流程。
- 离线锁文件检查、wheel 和源码包构建通过。仓库的包内容检查分别核对了 106 和 413 个条目。在另一个只装默认依赖的干净环境中可导入新旧编排接口，源码指纹一致。

### 全量回归

按测试文件名 `test_` 后的首字母分成两组。分别通过 689 和 1,225 项，跳过 4 和 9 项。合计 **1,914 项通过、13 项跳过、0 项失败**。独立收集的 1,927 个用例与两份 JUnit 报告逐项一致，无重叠、无遗漏。新增 53 个用例全部通过。

11 项因当前 Windows 环境的链接、权限、进程组或特殊文件条件跳过。另两项需要单独启用真实 Codex CLI 端到端测试和真实资料 QMD 测试，本轮未启用。使用合成资料的实际 QMD 运行时测试已执行。

第一次尝试把测试临时目录也放进 Git 工作树，导入保护按预期拒绝位于仓库内的收件目录。停止该次运行并清理临时目录后，从工作树重新执行两组测试，使用系统临时目录隔离合成资料。上表和测试计数仅使用各自完整的成功运行。

本地保留的验证记录位于被 Git 忽略的 `var/`，包括 `cv010-a.xml`、`cv010-b.xml`、`cv010-collection.txt` 和 `cv010-replay.json`。这些文件不在发行包内。自动审批策略阻止了对临时安装环境的递归清理，隔离解释器仍在 `var/v010-1213-sdk/Scripts/python.exe`，未注册到用户客户端。

### 复测入口

在开发环境运行以下命令。未提供模型目录时，真实语义模型的进程测试会跳过。独立安装探针需要另设 `CV_INSTALLED_PYTHON` 指向与当前源码指纹一致且安装了语义依赖的解释器。全部客户端和 QMD 可选检查分别见[跨目录验收](host-acceptance.md)和[中文检索](chinese-retrieval.md)。

```powershell
$env:PYTHONUTF8 = "1"
$env:CV_BGE_MODEL_DIR = "$env:LOCALAPPDATA/CogniVault/models/bge-small-zh-v1.5-75c43b0"
.venv/Scripts/python.exe -m pytest -p no:cacheprovider -q -rs tests/test_study_workflow.py tests/test_orchestration_domains.py tests/test_study_quote.py tests/test_study_semantic.py tests/test_evidence_bundle.py tests/test_mcp_tool_routes.py
```
