<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/cognivault-icon.png">
    <img src="docs/assets/cognivault-logo.png" alt="" width="112">
  </picture>
</p>

<h1 align="center">CogniVault</h1>

<p align="center"><strong>本地优先的个人知识库与长期记忆系统</strong></p>

<p align="center">
  <a href="https://github.com/abdullejan25-max/cognivault/releases/latest">下载最新版</a> ·
  <a href="docs/installation.md">安装指南</a> ·
  <a href="docs/architecture.md">系统架构</a> ·
  <a href="docs/privacy-boundary.md">数据与隐私</a>
</p>

CogniVault 将个人学习资料与 AI 客户端分离。教材、笔记、错题和长期记忆保存在本地，Codex、Hermes、WorkBuddy 等客户端通过模型上下文协议（MCP）按权限访问。更换助手时，已有的资料和复习进度可以继续使用，无需迁移整段对话。

CogniVault 分别保存**原始资料、分析版本与练习记录**。对于来自试卷的错题，可以回到原页核对题意，也可以对照历次解析和作答结果。复习计划依据实际登记的练习生成，修订解析不会改变练习次数。

## 核心能力

**[统一检索与原文核对](docs/learning-search.md)**

一次查询可覆盖教材、笔记、PDF 文档与错题。检索结果保留来源标识，支持回读原文、定位文档页码和核对引文。部分资料无法读取时，结果会标明缺失的范围。

**[长期记忆与历史对话](docs/memory-mvp.md)**

[导入的对话](docs/history-source-ingestion.md)保留原始来源，长期记忆单独记录依据、修订和失效历史。两者均按需启用，学习资料的统一检索不包含私人对话或记忆。

**[错题复习与进度交接](docs/learning-review.md)**

根据所选题目的练习记录安排复测，按知识点汇总近期表现。接入同一份错题库和记忆库的客户端可按题号重新读取进度。[交接清单](docs/learning-review.md#换个助手接着练)只包含题号、日期和题数上限。

## 快速接入

Windows 用户可下载[源码压缩包](https://github.com/abdullejan25-max/cognivault/releases/latest)（`Source code (zip)`），解压后按使用范围选择安装方式。

| 安装方式 | 适用范围 |
| --- | --- |
| [项目级安装](docs/installation.md#项目版) · `install.cmd` | 仅在当前 Codex 项目中启用。默认只读，可按需配置导入与写入权限 |
| [用户级安装](docs/installation.md#跨目录使用) · `install-user.cmd` | 在当前用户的 Codex 中跨目录使用，连接限定为只读 |

首次安装默认不接入个人资料。项目级安装需要在 Codex 中打开并信任项目目录。新建会话后，调用 `health_report` 核对运行版本，再[配置资料来源与权限](docs/installation.md#接入自己的资料)。保存练习结果需要用户确认、读写权限和已初始化的记忆库（Memory）。

[Codex Desktop](docs/codex-host-setup.md) · [Hermes](docs/hermes-host-setup.md) · [WorkBuddy](docs/workbuddy-host-setup.md) · [其他 MCP 客户端](docs/installation.md#其他客户端与自动化) · [手动安装](docs/installation.md#手动安装)

## 数据与隐私

资料存放在用户指定的本地目录。CogniVault 在本机执行检索和权限检查，AI 客户端负责理解问题和生成回答。使用云端模型时，客户端可能将检索到的原文、图片和学习记录发送给模型服务商。只读连接同样可以返回这些内容。

[访问范围与授权](docs/privacy-boundary.md) · [备份与恢复](docs/p13-recovery.md)

<a id="upgrade-from-the-former-distribution"></a>

## 项目文档

[功能与限制](docs/current-state.md) · [1.x 兼容范围](docs/compatibility.md) · [版本变更](CHANGELOG.md) · [升级指南](docs/installation.md#升级与版本核对) · [旧包迁移](docs/installation.md#从旧包升级) · [持续集成](https://github.com/abdullejan25-max/cognivault/actions/workflows/ci.yml?query=branch%3Amain)

项目采用 [Apache-2.0](LICENSE) 许可证。可选组件的许可条件见[依赖说明](docs/license-audit.md)。
