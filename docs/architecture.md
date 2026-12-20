# CogniVault 的本地架构

以重做一道题为例。助手负责听懂“上次那道传送带的题”，选取关键词，判断找回的题目是否相符。CogniVault 负责查找有权读取的资料，按题号取回原题，按明确的请求保存练习结果。两者通过 MCP（客户端调用外部工具的协议）连接。

## 从客户端到本地资料

```text
AI 客户端
  ↓ 本机标准输入输出（stdio）
MCP 服务                 列出可用工具，检查参数，转交请求
  ↓
Gateway（本地访问入口）   核对权限，调用对应服务
  ↓
检索、文档、错题、练习等服务
  ↓
配置中指定的资料目录、索引和数据库
```

客户端启动 `cognivault.transports.mcp_stdio`。每个进程根据自己的配置建立 [Gateway](../src/cognivault/gateway.py)。两个客户端可以分别启动进程，读取同一份持久记录。会话上下文、进程内状态和访问权限各自独立。

[核心工具声明](../src/cognivault/transports/core_tools.py)集中定义参数、可见条件和处理函数，[协议入口](../src/cognivault/transports/mcp_stdio.py)负责工具发现、资源读取和结果封装。Gateway 执行时再次检查权限。进程内的 Python 应用也可以直接调用 Gateway，读取、计数、判断存在性与写入都遵守同样的限制。

## 一道题如何从检索走到复习

1. **找候选。** [统一检索](../src/cognivault/learning_search.py)按指定范围分别查询教材与笔记、文档、错题。保留各自的顺序和可用状态。聊天记录和长期记忆另走 `retrieve_evidence` 等接口。教材查询和引文核对由[教材服务](../src/cognivault/study_service.py)处理。
2. **核对题目。** 旧答案或分析也可能命中关键词，错题摘录只展示题干。助手按来源编号核对原件。错题处理的完整规则由服务通过 `study-workflow://wrong-answer` 提供，所有客户端引用[同一份工作流](../src/cognivault/workflows/wrong_answer.md)。
3. **登记练习。** [练习服务](../src/cognivault/practice.py)以题号关联 Memory 中的练习版本。请求带上读取时的版本和本次练习的唯一标识，便于识别并发变更与重复提交。练习次数独立于解析的修订次数。
4. **刷新计划。** [复习入口](../src/cognivault/review_session.py)读取所选题目的记录，由[调度规则](../src/cognivault/review_schedule.py)计算到期题、知识点和近期表现。交接字段 `handoff` 只含题号、日期和队列上限。另一个客户端用自己的权限重新计算计划。

[客户端辅助函数](../src/cognivault/orchestration/daily_review.py)可在确认保存后核对任务、登记、回读并刷新计划。单独调用 `record_practice` 只返回登记回执，客户端仍需回读。详见[错题重做和跨客户端复习](learning-review.md)。

## 哪一份记录算原件

| 资料 | 保存和核对方式 |
| --- | --- |
| 教材与笔记（Study） | 以配置的原始资料为准。QMD 索引和可选的[中文语义检索](semantic-study.md)用来定位段落，引用时回读 |
| 附件与文档（Assets、Documents） | 原始字节单独登记。[PDF 解析](../src/cognivault/adapters/_pdf_extraction.py)、[页面渲染](../src/cognivault/adapters/_pdf_rendering.py)和文字识别产生的内容可以追溯到原文件 |
| 错题（Wrong Answers） | 题目保留来源和页码等线索。解析按版本追加，知识点汇总采用最新解析的标签 |
| 对话（History） | [原始来源](history-source-ingestion.md)与[整理后的消息](history-normalization.md)分开。只有边界、角色和顺序可靠时才生成对话。原始发生时间与导入时间分别记录 |
| 长期记忆（Memory） | [记忆](memory-mvp.md)保留来源、版本和失效记录。待审候选需要另行审核。来源存在只能证明可以追溯，内容仍需核实 |

历史导入记录中的 `study_system` 表示当时写入记录的系统。已有记录按原样校验，新客户端使用 `cognivault` 注册。[旧包升级说明](installation.md#从旧包升级)列出了仍保留的启动兼容入口。

## 权限与扩展

- [运行配置](../src/cognivault/runtime.py)分别控制资料位置和权限。省略权限时只有 `read`。导入、写入、批量投影和管理有独立权限。调用方自报的名称只用于追溯，不能验证身份。详见[资料与隐私](privacy-boundary.md)。
- [任务编排库](agent-orchestration.md)由客户端应用按需调用。执行器只交回候选结果，可信应用校验后经 Gateway 操作数据。外传材料需要单独授权。Gateway 本身不调用生成式模型，不开放任意命令或 SQL。
- 投影是供 Obsidian 等工具查看的副本。批量读取要求 `projection` 权限，写入器只管理清单中的文件。[恢复](p13-recovery.md)在隔离目录核对清单、内容和来源，再通过 Gateway 回读。两类副本都不接管原资料。

[功能与限制](current-state.md) · [设计决策记录](adr/) · [架构审查](architecture-review-2026-12-12.md) · [拆分与验证记录](architecture-and-validation-2026-12-13.md)
