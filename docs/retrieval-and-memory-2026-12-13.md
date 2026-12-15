# 第二轮检索、Memory 和客户端验收

2026 年 12 月 13 日，Windows 本地开发工作树。原有 QMD 和空白配置继续保持原行为。可选的语义检索适合找候选原文，当前证据不足以让它直接决定答案或自动批准长期记忆。

## 检索改动值不值得保留

[条件检查](../src/cognivault/study_conditions.py)区分问题中明确改变的条件、要求保持不变的条件和待求量。遇到相冲突的条件会跳过段落。对缺少必要单位、字面引文等信息的片段，允许作为单独的线索返回。跨域证据仍然排除线索。所有检查都只在语义后端运行，未改动模型和相似度门槛。

保留这项改动的理由是已知同主题误报减少，同时丢失的两条正确主结果仍作为线索可查。限制也很明显。它对全新干扰题的改善很小，遇到主题一致、事实不同的材料仍频繁误判。

| 合成题集 | 有答案 | 首条正确，旧 → 新 | 无答案 | 错误主结果，旧 → 新 | 新版无答案线索 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [blind](../tests/fixtures/retrieval/semantic-blind.json) | 12 | 4 → 4 | 6 | 0 → 0 | 4 |
| [extra](../tests/fixtures/retrieval/semantic-extra.json) | 16 | 8 → 8 | 8 | 0 → 0 | 3 |
| [final](../tests/fixtures/retrieval/semantic-final.json) | 14 | 8 → 8 | 8 | 1 → 0 | 1 |
| [transfer](../tests/fixtures/retrieval/semantic-transfer.json) | 18 | 15 → 13 | 12 | 11 → 1 | 4 |
| [contrast](../tests/fixtures/retrieval/semantic-contrast.json) | 15 | 14 → 14 | 15 | 13 → 8 | 7 |
| [audit](../tests/fixtures/retrieval/semantic-audit.json) | 12 | 11 → 11 | 12 | 12 → 11 | 1 |
| 合计 | 87 | 60 → 58 | 61 | 37 → 20 | 20 |

前三组来自上一轮。`transfer` 和 `contrast` 在本轮先后用于发现问题并调整检查。只有 `audit` 在本轮最后一次修改后才揭晓。六组合计用于回归比较，不能据此估计真实用户的命中率。每组都含有自编笔记和人工指定的答案索引，无答案题刻意选用了主题相近的材料。两版均无执行错误。

**线索的代价。** 有答案题中的正确线索从 22 次增至 24 次。两道被降级的问题分别涉及从公式推算太阳高度、从碱基比例推算另一种碱基的占比。相关笔记能提供算法，但未复述题中的数值。无答案题中的线索也从 11 次增至 20 次。新版的 61 道无答案题只有 21 道同时没有主结果和线索。

**仍然会错的例子。** 一篇笔记记录运动会两天的最高气温，问第二天最低气温时仍会命中。另一篇记载宋代商铺开设地点发生变化，无法据此回答营业时间限制。两道题都需要核对原文支持的具体事实。后续优先评估能判断段落是否支持结论的方法，另留不参与开发的新题，不再围绕这两道题追加例外。

## 复测依据

使用同一个量化模型、每组相同的文件与问题，分别运行上一轮用户安装版和当前工作树。两次均通过正式 Gateway，在临时目录使用合成资料。未查询个人教材、笔记、错题或对话。详见[环境准备和复测命令](semantic-study.md)。

| 项目 | 核对值 |
| --- | --- |
| 旧版 Python 源码 SHA-256 | `9f06c02268be88a9d5bb0014d0101a92c2b25d5129d3bfdc05bcad9b58c78532` |
| 新版 Python 源码 SHA-256 | `82359a40d18232091929edb77222dfa332e21d5060684b5202470fe4206074ad` |
| 模型版本 | `75c43b069aac4d136ba6bc1122f995fedcfd2781` |

评测脚本默认会从工作树加载包。仅切换 Python 路径可能仍然测到相同的源码。对比旧安装版时，可在源码目录先从隔离解释器加载安装包，再运行同一份评测脚本。核对报告中的 `source_sha256` 不同，`fixture` 和 `model_revision` 一致。

```powershell
$runner = "import cognivault, runpy, sys, os; sys.path.insert(0, os.path.abspath('scripts')); runpy.run_module('evaluate_semantic', run_name='__main__')"
& $oldPython -I -X utf8 -c $runner --suite audit --model-dir $models
.venv/Scripts/python.exe -X utf8 scripts/evaluate_semantic.py --suite audit --model-dir $models
```

## Memory 边界

把标识、输入校验、摘要和版本保护规则集中到[共享校验模块](../src/cognivault/memory_contracts.py)，把表、索引、触发器与记录读取移入[共享 SQL 模块](../src/cognivault/adapters/memory_sql.py)。初始化与离线完整性检查无需导入候选服务。候选读取无需导入具体存储类。[依赖边界测试](../tests/test_memory_boundaries.py)覆盖冷启动和已审核候选。候选写入仍复用存储对象的内部事务方法，后续可以继续整理。

使用 `98d71a3` 对应的 Memory 模块与新实现分别建立临时合成库。基础 24 项、含候选 33 项数据库结构定义逐字一致。旧版写入后由新版读取、新版写入后由旧版读取均通过。重复提交复用原记录，回执一致，完整性核验通过。没有对私人库执行迁移。

## 客户端的实际验证范围

- Codex CLI 正确读取注册。两个独立的 `codex app-server` 进程在不同的空目录中使用同一临时只读配置，各自发现完全相同的 18 个只读工具。该检查没有创建聊天、调用外部模型或登录真实账号。
- 临时 Hermes 命令行工具完成连接和工具发现。WorkBuddy 随附的 CodeBuddy 命令行工具报告已连接。三份配置经 Python MCP SDK 核对均为 18 个只读工具，源码指纹与当前工作树一致。参见[复测说明](host-acceptance.md)。
- 真实 Codex 桌面新聊天的两次创建请求都被审批策略拒绝。为该检查添加的空白只读注册已撤销，用户配置逐字节复原。WorkBuddy 临时实例出现启动修复窗口，界面访问未获批准，未操作修复，已关闭临时实例。Hermes 已知桌面快捷方式指向的程序缺失。
- 真实桌面重启、现有账户新聊天自动加载和模型自主使用仍未验收。上述命令行和协议结果不能替代这些项目。
