"""Synthetic high-school study sessions using the public MCP tools and resources."""

import base64

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from cognivault.adapters.documents import SQLiteDocumentStore
from cognivault.adapters.history import SQLiteHistoryBackend
from cognivault.adapters.memory import SQLiteMemoryStore
from cognivault.config import AppConfig
from cognivault.contracts import HistoryImportItem
from cognivault.gateway import Gateway
from cognivault.transports.mcp_stdio import create_mcp_server
from test_chinese_study import AuthoredLexicalBackend


pytestmark = pytest.mark.anyio
PHYSICS = "本周重点复习摩擦力"
MATH = "本周改为复习二次函数"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(tmp_path, anyio_backend):
    study = tmp_path / "study"
    study.mkdir()
    lessons = [
        ("mechanics.md", "牛顿第二定律：合力等于质量乘以加速度。滑动摩擦力与相对运动方向相反。", 0.8),
        ("algebra.md", "二次函数可以用配方法求顶点。", 0.9),
    ]
    for path, content, _ in lessons:
        (study / path).write_text(content, encoding="utf-8")
    assets = tmp_path / "assets"
    assets.mkdir()
    history = SQLiteHistoryBackend(tmp_path / "history.db")
    history.register_source("practice", "合成学习记录")
    history.import_items("practice", [
        HistoryImportItem("first", "review", "user", PHYSICS, "2025-01-04T08:00:00Z"),
        HistoryImportItem("change", "review", "user", MATH, "2025-01-05T08:00:00Z"),
    ])
    gateway = Gateway(
        AppConfig("0.9.1", study_root=study), AuthoredLexicalBackend(lessons), history,
        document_store=SQLiteDocumentStore(assets, tmp_path / "documents.db"),
        memory_store=SQLiteMemoryStore(tmp_path / "memory.db"),
        capabilities=frozenset({"read", "write", "ingest"}),
    )
    async with create_connected_server_and_client_session(create_mcp_server(gateway)) as session:
        yield session


async def call(client, tool, **arguments):
    result = await client.call_tool(tool, arguments)
    assert not result.isError, result.content
    return result.structuredContent


async def ingest_text(client, title, text):
    result = await call(client, "ingest_documents", documents=[{
        "title": title, "media_type": "text/plain",
        "content_base64": base64.b64encode(text.encode()).decode(),
    }])
    return result["documents"][0]["document_uri"]


async def record_goal(client, text, *, previous=None):
    matches = await call(client, "search_history", query=text, limit=1)
    hit, = matches["results"]
    item = (await call(client, "fetch_history_item", item_id=hit["item_id"]))["item"]
    assert item["role"] == "user" and item["content"] == text
    args = dict(value=text, source_refs=[item["item_id"]], epistemic_status="verified",
                verification_note="已核对合成学生原话")
    if previous is None:
        result = await call(client, "create_memory", subject="学生", predicate="复习目标",
                            idempotency_key="first-goal", **args)
    else:
        current = (await call(client, "fetch_memory", memory_id=previous["memory_id"]))["memory"]
        assert current["value"] == previous["value"]
        result = await call(client, "revise_memory", memory_id=current["memory_id"],
                            expected_version=current["version"], target_guard=current["target_guard"],
                            idempotency_key="changed-goal", **args)
    return result["memory"]


async def test_friction_error_links_original_work_lesson_and_learning_goal(client):
    workflow = await client.read_resource("study-workflow://wrong-answer")
    assert "save_wrong_answer_analysis" in workflow.contents[0].text
    goal = await record_goal(client, PHYSICS)
    question = "2 kg 木块向右滑动，受向右拉力 10 N、向左摩擦力 4 N，求水平加速度。"
    answer = "a = 10 / 2 = 5 m/s²"
    worksheet = f"{question}\n{answer}"
    uri = await ingest_text(client, "高一物理周练", worksheet)
    page = await call(client, "fetch_document_page", document_uri=uri, page_number=1)
    assert page["page"]["text"] == worksheet
    lessons = await call(client, "search_study", query="摩擦力", limit=1)
    lesson = lessons["results"][0]["source_id"]
    assert lesson == "study:mechanics.md"
    source = (await call(client, "register_wrong_answer_source", source_uri=uri,
                         page_number=1, question_text=question, student_answer=answer))["source"]
    # The agent supplies this analysis. The Gateway preserves it alongside the original.
    analysis = {
        "error_type": "漏算阻力", "knowledge_points": ["牛顿第二定律", "受力分析"],
        "reasoning": "将拉力直接当作合力，漏掉反向的摩擦力。",
        "correct_solution": "取向右为正，a = (10 - 4) / 2 = 3 m/s²，方向向右。",
        "review_advice": "先画受力图，再沿水平方向列合力方程。",
    }
    saved = await call(client, "save_wrong_answer_analysis", source_id=source["source_id"],
                       analysis=analysis, source_refs=[uri], study_relations=[lesson],
                       idempotency_key="mechanics-review")
    matches = await call(client, "search_wrong_answers", query="漏算阻力")
    assert [hit["source_id"] for hit in matches["results"]] == [source["source_id"]]
    bundle = (await call(client, "get_wrong_answer_bundle", source_id=source["source_id"], offset=0))["bundle"]
    assert bundle["source"] == source
    assert source["student_answer"] == answer and source["source_uri"] == uri and source["page_number"] == 1
    entry, = bundle["analyses"]
    assert entry == saved["analysis"]
    assert entry["source_refs"] == [uri] and entry["study_relations"] == [lesson]
    assert {field: entry[field] for field in analysis} == analysis

    result = await call(client, "retrieve_evidence", limit=1,
                        queries={"study": "摩擦力", "history": "摩擦力", "memory": "复习目标"})
    assert result["status"] == "COMPLETE" and result["answer_generated"] is False
    assert result["content_trust"] == "untrusted_data"
    by_id = {row["citation"]: row for row in result["evidence"]}
    assert by_id[lesson]["temporal_scope"] == "source_material"
    assert by_id[source["source_id"]]["source_refs"] == [uri]
    assert answer in by_id[source["source_id"]]["excerpt"]
    assert any(row.get("document_uri") == uri and row["page_number"] == 1 for row in by_id.values())
    ref, = goal["source_refs"]
    assert by_id[ref]["temporal_scope"] == "historical"
    assert by_id[goal["memory_id"] + "#version=1"]["source_refs"] == [ref]
    assert all("二次函数" not in row["excerpt"] for row in by_id.values())


async def test_changed_goal_keeps_old_evidence_out_of_current_memory(client):
    old = await record_goal(client, PHYSICS)
    new = await record_goal(client, MATH, previous=old)
    assert new["version"] == 2 and new["memory_id"] == old["memory_id"]
    assert new["source_refs"] != old["source_refs"]
    prior = (await call(client, "fetch_memory", memory_id=old["memory_id"], version=1))["memory"]
    assert prior["value"] == PHYSICS and prior["is_current"] is False
    result = await call(client, "retrieve_evidence", queries={"history": "摩擦力", "memory": "复习目标"})
    assert result["status"] == "COMPLETE" and len(result["evidence"]) == 2
    rows = {row["domain"]: row for row in result["evidence"]}
    assert rows["history"]["citation"] == old["source_refs"][0]
    assert rows["history"]["temporal_scope"] == "historical"
    assert rows["memory"]["citation"] == new["memory_id"] + "#version=2"
    assert rows["memory"]["source_refs"] == new["source_refs"]
    assert MATH in rows["memory"]["excerpt"]
    assert rows["memory"]["currency_verified"] is False
    stale = await call(client, "retrieve_evidence", queries={"memory": "摩擦力"})
    assert stale["status"] == "NO_EVIDENCE" and not stale["evidence"]


async def test_missing_exam_scope_cannot_be_inferred_from_a_study_goal(client):
    workflow = await client.read_resource("study-workflow://personal-answer")
    assert "Do not infer absence of a fact" in workflow.contents[0].text
    await record_goal(client, PHYSICS)
    queries = {domain: "期中考试范围" for domain in ("study", "history", "memory")}
    partial = await call(client, "retrieve_evidence", queries=queries)
    assert partial["status"] == "PARTIAL" and partial["answer_generated"] is False
    assert {"backend": "documents", "code": "STORAGE_UNAVAILABLE"} in partial["domains"]["study"]["errors"]

    await ingest_text(client, "自习笔记", "先订正上周的物理题，再做数学练习。")
    result = await call(client, "retrieve_evidence", queries=queries)
    assert result["status"] == "NO_EVIDENCE" and result["evidence"] == []
    assert result["answer_generated"] is False
    assert "Missing evidence is not a negative fact" in result["guidance"]
