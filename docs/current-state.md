# 功能与限制

本页对应 [v0.14.0](releases/v0.14.0.md)。[下载发行版](https://github.com/abdullejan25-max/cognivault/releases/latest)后，先在实际使用的客户端调用 `health_report`，查看 `runtime.package_version`。如果和预期不同，按[版本核对步骤](installation.md#升级与版本核对)检查服务。

## 现在可以做什么

| 想做的事 | 范围和限制 |
| --- | --- |
| [用同一个词找教材、文档和错题](learning-search.md) | 每类最多返回 5 条候选。某类资料无法读取时会单独标出。引用前请核对原文、题目条件和页码 |
| [重做错题](learning-review.md) | 练习结果由使用者报告。修改分析不会增加练习次数。需要错题库和已初始化的 Memory。只读连接可以查计划，保存还要有写权限 |
| [看复习进度](learning-review.md#如何安排复习) | 每次选 1 到 20 道题，每题最多取最近登记的 20 次练习。七天统计只覆盖这组题。更早记录未纳入时会标出统计不完整 |
| 换客户端继续做 | 两端需接入同一份错题库和 Memory。将计划里的 `handoff` 交给新客户端重新查询。没有后台推送、跨设备同步或权限转让 |
| [查过去的对话](history-source-ingestion.md)或[长期记忆](memory-mvp.md) | 需另行配置并授权。只保留了原始文件的内容未必能按消息检索。历史说法和待审核的记忆不能直接当作当前事实 |

## 哪些情况需要自己确认

- **客户端是否连上。** Windows [项目版和用户版](installation.md)的作用范围不同。用户版为 Codex 注册只读服务，给 Hermes、WorkBuddy 生成配置示例。请在目标客户端新建会话并做一次已知内容的查询。
- **交接能否用在自己的环境里。** v0.14.0 使用隔离的合成题，验证了 DeepSeek Harness 命令行选题、Codex 应用服务接续进度。日常桌面聊天是否加载对应服务，还要逐端确认。可参考[隔离验收方法](host-acceptance.md)。
- **相似内容是否切题。** 可选的[本地中文语义检索](semantic-study.md)默认关闭。[两组合成题](study-review-2026-12-13.md)里，32 道缺少正确依据的题有 24 道仍返回了相近材料。这个结果只描述当时的测试集。
- **复习建议是否合适。** 复测间隔依据固定规则计算，尚未通过长期学习效果评估。
- **网络接入。** 目前提供本机 stdio MCP 服务。[ChatGPT 网页版与隧道](chatgpt-integration.md)仅有接入方案，没有完整联调结论。

## 以前的记录

- [历次版本变化](../CHANGELOG.md) · [架构审查](architecture-review-2026-12-12.md) · [模块拆分](architecture-and-validation-2026-12-13.md) · [检索评测](retrieval-and-memory-2026-12-13.md)
- [原项目状态页存档](https://github.com/abdullejan25-max/cognivault/blob/083aeb9b0e7fa9759d8cda1520d0e4e984d7ecbc/docs/current-state.md)保留各阶段的主机测试、导入计数、恢复结果及当时的限制。这些数字只适用于记录中的日期和环境。
- [阶段验收记录](checkpoints/) · [历史资料核对](p13-history-completion-checkpoint.md) · [备份与恢复](p13-recovery.md) · [旧系统退役记录](p13-v1-retirement.md)
