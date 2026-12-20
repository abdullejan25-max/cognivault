# 错题重做和跨客户端复习

要查看复习计划，先[接入错题库和已初始化的 Memory](installation.md#接入自己的资料)。只读连接可以看计划和已有记录，保存一次重做需要同时具备读写权限。

## 从一道题开始

> 找一下我做过的传送带错题，先出一道。不要提示，也先别保存。

助手用[统一检索](learning-search.md)只查错题，和你核对是哪几道，再从计划里选一道到期的题。先看题干，必要时按 `study-workflow://wrong-answer` 核对原图。

> 我看了提示才做出来，记为借助提示。下一题是什么？

你明确要求保存、结果也清楚时，助手才能登记这次练习。看了几次解析、改了几处错因，都不算重做。只想讨论解法，可以不保存。

## 换个助手接着练

1. 请原来的助手“把这组题复习计划里的 `handoff` 发给我，只要这个字段”。它包含题号、日期和题数上限，不含答案、凭据或本机路径。
2. 在有权读取**同一份错题库和 Memory** 的另一个客户端粘贴这段内容，告诉助手“用这份清单重新调用 `plan_review`，看看今天还有哪道题没做”。如果已经跨天，请改用当天的本地日期。
3. 新客户端按自己的权限重新读取记录。今天没有下一题时就停下。交接不会自动发送消息、同步文件或授予写权限。

只交接清单也要留意新客户端使用的模型。重新查询后，题目和学习记录可能进入模型上下文。详见[资料与隐私](privacy-boundary.md)。

## 接口和边界

| 工具 | 输入及行为 |
| --- | --- |
| `search_learning` | 指定 `domains=["wrong_answers"]`，每次最多 5 个候选。旧作答可能触发命中，结果仅供选题 |
| `get_practice` | 传入一个已登记的 `source_id`。返回练习版本、最近登记的练习和最新分析中的知识点、错因。每页最多 20 条，支持 `offset` |
| `plan_review` | 传入 1 至 20 个不同的 `source_ids` 和日期 `as_of`，格式为 YYYY-MM-DD。队列上限 `limit` 默认 10，最多 20。返回下一题、今日队列、近七天统计和知识点概况 |
| `record_practice` | 传入题号、实际练习日期 `date`、结果 `outcome`、练习版本 `expected_version` 和请求标识 `idempotency_key`。禁止未来日期。保存后，客户端应另调 `get_practice` 回读 |

练习结果为使用者报告，系统不自动评分。首次练习版本为 0。每次新的真实练习用新的唯一请求标识，重试同一次请求必须复用原标识和内容。并发冲突时先刷新，不能随意改版本重试。分析修订与练习分别计数。知识点按最新分析的标签分组，改标签会改变历史汇总的分组方式。

## 如何安排复习

- `correct` 表示独立答对，`incorrect` 表示独立答错，`assisted` 表示使用了提示或答案，`skipped` 表示跳过。结果不确定时不记录。
- 同题同日只取一次结果计算掌握情况，依次优先考虑答错、借助提示、独立答对、跳过。周统计单独计算截至指定日期的七天内所有已登记次数，包含跳过。
- 独立答对后依次间隔 3、4、14 天安排复测。提前答对不会推迟原定日期。答错或借助提示后次日再练。跳过保留到期日，今天已处理的到期题排在其他题后，计入 `deferred_count`。当 `next_task` 为空时停止自动出题。
- 同题三次按间隔独立答对会暂记为 `retained`，到期后要再测。一个知识点至少需要两道有独立作答的不同题才给出整体判断。趋势比较最近四个独立作答日的前两天和后两天。样本不足时显示 `insufficient_evidence`。
- 计划只覆盖所选题目，每题取最新登记的 20 条记录。有更早记录时标记 `partial`，七天统计可能不全，该题保守列入待核对队列，不判定掌握。以上间隔是可解释的调度规则，尚未用长期学习结果校准。

## 已连接客户端的调用示例

```python
from cognivault.orchestration.daily_review import review_from_query, save_and_refresh
from cognivault.orchestration.ports import MCPGatewayPort

port = MCPGatewayPort(session)  # 由已连接的客户端提供会话
selection = await review_from_query(port, "分数加法", local_day, limit=3)
if selection["status"] == "READY":
    show_question(selection["plan"]["next_task"]["question_text"])

# 在已展示题目、收到作答和保存授权后执行
if selection["status"] == "READY" and user_requested_save:
    result = await save_and_refresh(
        port, selection["plan"], outcome=reported_outcome,
        idempotency_key=stable_request_key, confirmed=True,
    )
```

自动选题遇到无证据、材料部分不可读或来源不可用时停止。任一候选的题干预览中找不到检索词时，返回 `SELECTION_REQUIRED` 和候选列表。助手核对选题范围后用选中的题号调用 `plan_review`。没有到期题时返回 `NOT_DUE`，剩余到期题今天全部处理过时返回 `PAUSED`。选择器只处理本次候选，`more_matches` 提醒还有其他匹配项。助手负责判断是否适用。

保存助手会先核对最新任务。收到成功回执后再次读取练习记录，并刷新计划。只有这两步都匹配才返回 `RECORDED`。`READBACK_PENDING` 或 `REFRESH_PENDING` 需要补查，不要重写。若上次回执丢失，系统能在最近一页找到题号、请求标识、日期、版本和结果完全一致的记录时，返回 `ALREADY_RECORDED`，不补造回执。其他过期任务按冲突处理。

合成回归可运行 `python -m pytest -q tests/test_learning_flow.py tests/test_practice.py tests/test_review_schedule.py tests/test_daily_review.py`。正式客户端的在线测试默认跳过，需显式启用且仅使用隔离合成题。
