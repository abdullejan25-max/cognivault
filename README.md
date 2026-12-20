<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/cognivault-icon.png">
    <img src="docs/assets/cognivault-logo.png" alt="" width="112">
  </picture>
</p>

<h1 align="center">CogniVault</h1>

<p align="center">
  <a href="https://github.com/abdullejan25-max/cognivault/releases/latest">下载最新版</a> ·
  <a href="docs/installation.md">安装与接入</a> ·
  <a href="docs/learning-review.md">错题复习</a> ·
  <a href="docs/privacy-boundary.md">资料与隐私</a>
</p>

> 帮我找找上次那道传送带的题。就是我把摩擦力方向画反的那道。先别给我看答案，我想再做一遍。

CogniVault 是放在自己电脑上的学习资料库。记不清是哪张卷子、第几题了？可以让 AI 助手用“传送带”这个词[查一查教材、讲义和错题](docs/learning-search.md)，对照原图找回那道题。

做完再翻开课本，看看“相对运动”那一段是怎么写的。如果这次看了提示才做出来，也可以如实记一笔。练习记录和解析分开保存，改两次解析，仍然只算练了一次。

换个助手复习时，把[这组题的清单](docs/learning-review.md#换个助手接着练)交给它。只要它能读取同一份错题和练习记录，就能查到上次做到哪儿了。

## 第一次用

你需要一个支持 MCP 的 AI 客户端。MCP 是助手调用本机工具的协议。下面以 Windows 上的 [Codex](docs/codex-host-setup.md) 为例。

1. 在[下载页](https://github.com/abdullejan25-max/cognivault/releases/latest)选择 **Source code (zip)**，解压到准备长期保留的目录，双击 `install.cmd`。
2. 用 Codex 打开这个目录，确认信任项目。新建会话后发送“请调用 cognivault 的 health_report，告诉我运行版本和已接入的资料。”
3. 首次安装默认只读，还没有接入资料。可以先用[一条虚构的笔记试搜](docs/installation.md#试搜一条笔记)，再[接入自己的资料](docs/installation.md#接入自己的资料)。

只查错题，接入错题库就够了。要看复习计划，还需要启用保存练习记录的本地存储（Memory）。登记结果需要你的确认和服务的读写权限。

[跨目录只读安装](docs/installation.md#跨目录使用) · [手动安装](docs/installation.md#手动安装) · [Hermes](docs/hermes-host-setup.md) · [WorkBuddy](docs/workbuddy-host-setup.md) · [其他客户端](docs/installation.md#其他客户端与自动化)

## 谁能看到这些资料？

你选择接入哪些本地资料、允许助手做什么。统一检索不查聊天记录或长期记忆。需要找以前的对话，可以另行[导入历史记录](docs/history-source-ingestion.md)。希望长期记住的内容也可以[单独保存](docs/memory-mvp.md)。

如果助手使用云端模型，返回给它的题干、图片或原文片段也可能发给模型服务商。即使是只读连接也能返回原文，使用前请确认[哪些会话可以读取资料](docs/privacy-boundary.md)。

<a id="upgrade-from-the-former-distribution"></a>

## 更多说明

- [升级与版本核对](docs/installation.md#升级与版本核对) · [从旧包升级](docs/installation.md#从旧包升级) · [变更记录](CHANGELOG.md)
- [功能与限制](docs/current-state.md) · [架构](docs/architecture.md) · [备份与恢复](docs/p13-recovery.md) · [自动化测试](https://github.com/abdullejan25-max/cognivault/actions/workflows/ci.yml?query=branch%3Amain)
- [Apache-2.0 许可证](LICENSE) · [可选组件许可说明](docs/license-audit.md)
