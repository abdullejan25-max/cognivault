# 本地中文语义检索

**试用限制**　[v1.0.0 复测](release-validation-1.0.md)中，pilot 和 sealed 两组共 32 道只有近似材料的干扰题仍有 17 道返回主结果。处理数量、日期、实验对照和对象变化时，请在引用前检查原文条件。尤其不要依据相似度直接给出测量值。

适合用自然语言找少量精选笔记。服务把问题和段落编码为向量，按相似度、原词和中文同义表达筛选来源。模型推理在本机 CPU 上完成，运行时不会自动下载模型或上传文章。接收检索结果的客户端仍可能把片段发送给它使用的云端模型。

这项功能默认关闭。每份配置只能选择一个 Study 后端。已有的 QMD 配置可以继续用，试验时请另建只读配置，保留原文件。当前版本不会把已接入的教材、PDF、历史对话或错题自动加入语义检索。

## 准备环境

Windows 用户可以从源码目录安装带推理依赖的独立版本，保留已有客户端注册。

```powershell
.\install-user.cmd -NonInteractive -HostName none -WithSemantic
```

开发环境可用 `uv sync --locked --extra dev --extra semantic`。如还使用 PDF 扩展，同一次同步加上 `--extra pdf-ocr`。安装依赖和准备模型是两个步骤。

使用 [BGE-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) 的[固定版本 ONNX 文件](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781)。将仓库中的 `tokenizer.json` 和 `onnx/model_quantized.onnx` 放到同一个本地目录，文件名分别为 `tokenizer.json` 和 `model_quantized.onnx`，中间不保留 `onnx` 子目录。加载前会逐项核对[文件大小和 SHA-256](../src/cognivault/adapters/study_semantic.py)。不要使用 Git LFS 指针或名称相同的其他量化版本。

## 独立只读配置示例

把以下路径换成自己的测试目录。为避免扩大授权，先用虚构笔记试运行。这里的 `sources` 明确列出每一份允许检索的文件。

```toml
[gateway]
version = "1.0.0"

[study]
backend = "semantic"
root = "C:/Example/notes"
model_dir = "C:/Example/models/bge-small-zh-v1.5"
sources = ["physics/lesson.md", "notes.txt"]

[history]
backend = "not_configured"

[permissions]
capabilities = ["read"]
```

需要接入客户端时，按照[用户级安装说明](installation.md#跨目录使用)选择配置和注册范围。已有服务进程需要重新启动。用正式客户端调用 `search_study`，核对 `backend` 为 `local-bge` 并检查返回的相对路径。回到 QMD 时，恢复使用原配置并重启对应服务。只改安装依赖不会切换数据源。

## 结果怎么用

- `results` 是优先核对的原文片段。匹配依据包括原词、问句改写和向量余弦相似度。向量单独支持主结果的门槛为 0.68。有限的概念冲突及提问对象检查仍可能漏掉条件变化。分数不表示答案正确的概率。
- `related` 是可选线索。仅在没有主结果时才可能出现一条，要求相似度至少 0.50，有其他候选时还需领先至少 0.08。请先核对原文。`retrieve_evidence` 不会把它当成跨域证据。
- 无结果时可以换一个明确的关键词。遇到 `STUDY_UNAVAILABLE` 时检查依赖、模型版本、编码和来源可读性。范围错误、超限和超时会分别报错，不能视作无匹配。

[条件核对](../src/cognivault/study_conditions.py)覆盖部分明确的控制变量、时间、测量单位、否定和引文。识别到直接冲突时跳过相应段落。时间、组别、统计量、单位或所求量不符时，候选可能降为线索。带较长背景的问句还会检查末尾提问与原文的用字重合度。改写、换算和推导可能导致漏检。相同单位可以对应不同测量对象，反过来，原文也可能只给公式和演算条件。这两种情况下仍需要人工核对。

## 引用前的复核

语义主结果及其在 `retrieve_evidence` 中的条目带有 `citation_key` 和 `support_status=needs_review`。下面的检查适用于提供该标识的服务。

1. 对照原问题，核对原文的对象、条件、时间、范围、所求量。计算题还需检查推导所需的数据是否齐全。相关但条件不符时，说明缺少什么。
2. 如果只有线索，可从中选一个有辨识度的短语再次搜索。再查得到的主结果仍要对照最初的问题。不能直接引用线索。
3. 用只读工具 `check_study_quote` 传入拿到这条结果时的 `query`、`citation_key` 和连续原句 `quote`。工具会重新读取授权来源，检查当前前 20 条主结果。标识与检索词、相对来源和展示片段绑定，不授予任何访问权限。脱敏占位符和截断片段不能用于确认引文。

`QUOTE_FOUND` 表示展示片段中仍有这句话。结论是否成立由使用它的助手判断。`QUOTE_MISMATCH` 表示引文无法确认，`CANDIDATE_MISSING` 表示没有找到同一候选。后两种情况请放弃这次引用或重新检索。资料不可用时会单独返回错误。

## 资源上限

只接受 1 至 512 个明确列出的 UTF-8 Markdown 或文本文件（`.md`、`.txt`）。文件名使用相对路径和正斜杠。禁止通配符、父目录跳转以及链接绕过。单文件最多 1 MiB，合计最多 4 MiB。每段最多 360 个字符，每次前进 300 个字符，合计最多 1,024 段。任一上限都可能先触发。

每次查询重新验证并读取指定来源。只在进程内按段落内容的摘要复用向量，重启后重新计算。每个后端一次处理一个查询，等待和计算共用 45 秒预算。代码在处理步骤之间检查时限，单次底层库调用可能超过预算。首次查询还需要加载模型，较大的笔记集可能超时。Windows 标准输入输出服务先准备 NumPy，避免首次查询时与正在读输入的线程互相等待。

## 用合成题复测

以下命令优先加载工作树源码。要验证独立 wheel，请按[发行包复测](release-validation-1.0.md#复测)使用隔离入口。

在源码目录运行。修改模型路径和 QMD 入口以匹配本机安装。省略两个 QMD 参数时只测语义后端。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
$models = "C:/Example/models/bge-small-zh-v1.5"
.venv/Scripts/python.exe -X utf8 scripts/evaluate_semantic.py --suite final --model-dir $models `
  --qmd-node (Get-Command node.exe).Source `
  --qmd-cli "$env:APPDATA/npm/node_modules/@tobilu/qmd/dist/cli/qmd.js"
```

脚本创建隔离的合成资料和索引，结束时核对目录归属并清理本次临时目录。九套题分别用 `blind`、`extra`、`final`、`transfer`、`contrast`、`audit`、`pilot`、`sealed`、`release` 选择，均校验固定内容摘要。报告包含实际启动的 Python 源码指纹 `source_sha256`、题集摘要和模型版本。比较不同构建前核对三项。QMD 计分后另查一句已知原文，核对目标文件确实可查。该检查不计分。退出码 0 只表示检索过程和对照检查完成，命中质量仍需查看报告。

在同一终端可以进一步核对真实模型的首次搜索和独立安装版。将下面的版本目录换成安装器返回的值。未指定 `CV_INSTALLED_PYTHON` 时跳过独立安装版。

```powershell
$env:CV_BGE_MODEL_DIR = $models
$env:CV_INSTALLED_PYTHON = "$env:LOCALAPPDATA/CogniVault/user/versions/<版本目录>/Scripts/python.exe"
.venv/Scripts/python.exe -X utf8 -m pytest -q tests/test_study_semantic.py
```

实测范围、误报案例及上线建议见[架构与验收记录](architecture-and-validation-2026-12-13.md)。
