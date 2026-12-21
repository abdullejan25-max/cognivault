"""All sources are invented and served through the usual Gateway."""
import json
import os
from pathlib import Path
import sys

import pytest

from cognivault.contracts import GatewayError
from cognivault.runtime import load_gateway_from_config


def opened(tmp_path, sources=("first.md", "second.md"), *, caps=("read",), model=None):
    root = tmp_path / "study"
    root.mkdir(exist_ok=True)
    path = tmp_path / "config.toml"
    path.write_text(
        '[gateway]\nversion="0.9.1"\n[study]\nbackend="semantic"\n'
        f'root={json.dumps(root.as_posix())}\n'
        f'model_dir={json.dumps(str(model or tmp_path / "models"))}\n'
        f'sources={json.dumps(sources)}\n[history]\nbackend="not_configured"\n'
        f'[permissions]\ncapabilities={json.dumps(caps)}\n',
        encoding="utf-8")
    return load_gateway_from_config(path)


def test_config_is_lazy_and_refuses_read_before_touching_sources_or_model(tmp_path):
    gateway = opened(tmp_path, caps=("write",))
    with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
        gateway.search_study("一个例子")
    assert not (tmp_path / "models").exists()


@pytest.mark.parametrize("names", [[], ["../outside.md"], ["C:outside.md"], ["/outside.md"],
                                   ["a\\b.md"], ["a.md", "A.md"], ["a.db"], ["."], ["x/y/../a.md"],
                                   ["a//b.md"], ["a.md:alternate.md"], ["*.md"], ["NUL.md"],
                                   ["example/./chapter.md"], ["notes.txt", 1], ["a.md"] * 513])
def test_no_implicit_collection_or_wildcards(tmp_path, names):
    with pytest.raises(ValueError):
        opened(tmp_path, names)


def test_model_absence_is_not_treated_as_no_match_or_a_download_request(tmp_path):
    gateway = opened(tmp_path, ["first.md"])
    (tmp_path / "study/first.md").write_text("一段合成资料", encoding="utf8")
    with pytest.raises(GatewayError) as err:
        gateway.search_study("无法匹配的问题")
    assert err.value.code == "STUDY_UNAVAILABLE"
    assert str(tmp_path) not in str(err.value)
    assert not (tmp_path / "models").exists()


def test_hardlink_cannot_expose_a_note_outside_allowlist(tmp_path):
    gateway = opened(tmp_path, ["first.md"])
    outside = tmp_path / "secret.md"
    outside.write_text("唯一的秘密", encoding="utf-8")
    try:
        (tmp_path / "study/first.md").hardlink_to(outside)
    except OSError:
        pytest.skip("Hardlink unavailable")
    with pytest.raises(GatewayError, match="OUTSIDE_ALLOWLIST"):
        gateway.search_study("唯一的秘密")


def test_input_budget_fails_explicitly_without_loading_model(tmp_path):
    gateway = opened(tmp_path, ["first.md"])
    (tmp_path / "study/first.md").write_bytes(b"x" * (1024 * 1024 + 1))
    with pytest.raises(GatewayError, match="PAYLOAD_TOO_LARGE"):
        gateway.search_study("question")


def test_related_notes_are_not_evidence_and_must_pass_source_validation(tmp_path):
    from cognivault.adapters.study_semantic import SemanticHits
    from cognivault.contracts import BackendStudyHit

    class OnlyRelated:
        name = "local-bge"
        path = "first.md"

        def search(self, query, limit):
            return SemanticHits([], related=BackendStudyHit(
                "note", "See C:\\private\\lesson.md", "raw", self.path, 0.56))

    gateway = opened(tmp_path)
    gateway.study_backend = OnlyRelated()
    (tmp_path / "study/first.md").write_text("a note", encoding="utf8")
    found = gateway.search_study("lesson")
    assert found["results"] == []
    assert found["related"]["source_id"] == "study:first.md"
    assert "private" not in str(found)
    assert gateway.retrieve_evidence({"study": "lesson"})["evidence"] == []
    gateway.study_backend.path = "../outside.md"
    with pytest.raises(GatewayError, match="OUTSIDE_ALLOWLIST"):
        gateway.search_study("lesson")


def test_invalid_model_bytes_are_rejected_before_loading_the_runtime(tmp_path):
    from cognivault.adapters.study_semantic import BgeEncoder
    (tmp_path / "model_quantized.onnx").write_bytes(b"wrong")
    with pytest.raises(GatewayError, match="STUDY_UNAVAILABLE"):
        BgeEncoder(tmp_path)


@pytest.mark.parametrize("query,note,expected", [
    ("非金属单质的性质", "金属单质有导电性。", "none"),
    ("金属单质的性质", "非金属单质通常不易导电。", "none"),
    ("并联接法有哪些特点", "串联是把元件依次相接。", "none"),
    ("直流电如何产生", "这里讨论交流电的产生。", "none"),
    ("电压是否会影响导体的电阻率？", "电压影响通过电路的电流。", "related"),
    ("电压是否会影响导体的电阻率？", "研究导体电阻率和电压的关系。", "results"),
    ("并联与串联有何区别", "串联与并联有以下区别。", "results"),
    ("提高温度后，蒸发速度怎样变化？", "温度保持不变，风速增大会加快蒸发。", "none"),
    ("加热到更高的温度，盐的溶解度如何变化？", "只要温度和水量保持一致，搅拌会加快溶解。", "none"),
    ("保持温度不变，增大压强会怎样？", "恒压下升高温度会增大体积。", "none"),
    ("缩小体积，压强有什么变化？", "固定体积，压强随温度变化。", "none"),
    ("电压加倍时，电流如何变化？", "电压一定，电流与电阻成反比。", "none"),
    ("如果光照强度减弱，光合速率呢？", "温度、光照强度均不变，改变二氧化碳浓度。", "none"),
    ("升温后会怎样？", "在恒温条件下进行实验。", "none"),
    ("吉他的响度与振幅有什么关系？", "振动频率影响音调。", "none"),
    ("电流与电压的关系如何？", "电流随导线粗细改变。", "related"),
    ("逐渐加大拉力，摩擦力会如何变化？", "施加的拉力越大，弹簧就越长。", "related"),
    ("温度会升高吗？", "温度保持不变。", "results"),
    ("加热时温度升高了吗？", "晶体在熔化过程中温度保持不变。", "results"),
    ("是否一定会升温？", "温度不变。", "results"),
    ("在恒温条件下，体积如何变化？", "压力保持不变，升温后气体体积增大。", "none"),
    ("压强保持不变，温度升高时体积怎样变化？", "恒容下，升温时压强增加。", "none"),
    ("电流与电阻有什么关系？", "电流方向不会决定材料的电阻率。", "related"),
    ("电流与电阻有什么关系？", "在电压不变时电流和电阻成反比。", "results"),
    ("改变体积时压强不变吗？", "改变体积可以增大压强。", "results"),
    ("把水温从 30℃ 调到 40℃，如何读表？", "实验记录的温度固定在 30℃。", "none"),
    ("冬至日的昼长是多少？", "夏至日的昼长达到一年中最大值。", "none"),
    ("第3天的观察结果如何？", "实验只记录了第六天的成活率。", "none"),
    ("第3天的观察结果如何？", "第三天成活率达到最高。", "results"),
    ("第三天的结果如何？", "第二天为 90%，第三天为 92%。", "results"),
    ("第七天与第一天相比如何？", "第一天的记录在表中。", "related"),
    ("质量相同时，含有杂质的样品如何处理？", "这里仅适用于不含杂质的样品。", "none"),
    ("没有重复数字的情形呢？", "含有重复数字时，计数方式不同。", "none"),
    ("含有水分的物质", "含有水分的物质要密封保存。", "results"),
    ("在角速度不变时比较两者", "在线速度不变的前提下做比较。", "none"),
    ("水面温度与气温有何不同？", "这里比较水面温度和气温。", "results"),
    ("当天的地表温度是多少？", "当天记录到的空气温度为 25 ℃。", "none"),
    ("聚焦在 22 ℃ 时的记录", "在 20 ℃ 和 25 ℃ 时分别记录。", "related"),
    ("给所有数据都乘以 5，方差如何变化？", "给所有数据都加上常数，方差不变。", "related"),
    ("如何求函数的最小正周期？", "此例只展示图像的水平平移。", "related"),
    ("讨论“桃之夭夭”中叠词的作用。", "赏析“蒹葭苍苍”中叠词的作用。", "related"),
    ("讨论「桃之夭夭」中叠词的作用。", "桃之夭夭中叠词起到强调作用。", "results"),
    ("They have 的主语是什么？", "We have 的主语是 We。", "related"),
    ("They have 的主语是什么？", "they HAVE 的主语是 they。", "results"),
    ("汽车行驶了多少千米？", "全程耗时五分钟。", "related"),
    ("相距几公里？", "两地相距三千米。", "results"),
    ("加热所用的时间是几秒？", "只知道加热时温度为 3 摄氏度。", "related"),
    ("加热所用的时间是几秒？", "加热用时零点五秒。", "results"),
    ("样品中盐占百分之几？", "取样一百克，检测出含盐。", "related"),
    ("样品中盐占百分之几？", "盐的含量为 13%。", "results"),
    ("测量时长 12 秒后物体在哪？", "测量时长 2 秒后在原点。", "related"),
    ("测量时长 12 秒后物体在哪？", "测量时长十二秒后在原点。", "results"),
    ("水温为 16.5 ℃ 时记录了什么？", "水温为十六点五摄氏度时开始记录。", "results"),
    ("冰熔化时温度是否变化？", "冰熔化时温度不变。", "results"),
    ("不改变温度，仅搅拌会怎样？", "温度保持不变，搅拌只是加快溶解。", "results"),
    ("电压升高时，电流怎么变？", "电阻保持不变，随着电压升高，电流增大。", "results"),
    ("升温后溶解度怎么变？", "先在恒温下制备溶液。随后升温，溶解度上升。", "results"),
    ("升高温度会怎样？", "温度一定会影响速率，升高温度能加快反应。", "results"),
    ("温度不变是否意味着压强也不变？", "恒温下气体体积减小，压强变大。", "results"),
])
def test_score_alone_cannot_override_opposite_or_missing_target(tmp_path, query, note, expected):
    # Control only the external model. Simulate a very high cosine score
    # even when the passage discusses a different physical situation.
    class Vector:
        def __matmul__(self, other):
            return 0.91

    class Encoder:
        def encode(self, text):
            return Vector()

    gateway = opened(tmp_path, ["first.md"])
    (tmp_path / "study/first.md").write_text(note, encoding="utf8")
    gateway.study_backend._encoder = Encoder()
    result = gateway.search_study(query)
    assert bool(result["results"]) == (expected == "results")
    assert ("related" in result) == (expected == "related")
    assert bool(gateway.retrieve_evidence({"study": query})["evidence"]) == (expected == "results")


def test_real_conflicting_conditions_do_not_reach_evidence(tmp_path):
    model = os.environ.get("CV_BGE_MODEL_DIR")
    if not model:
        pytest.skip("Needs explicit local BGE model")
    gateway = opened(tmp_path, ["first.md"], model=model)
    fixture = json.loads((Path(__file__).parent /
                          "fixtures/retrieval/semantic-final.json").read_text(encoding="utf8"))
    (tmp_path / "study/first.md").write_text(fixture["notes"][10], encoding="utf8")
    question = fixture["questions"][20][0]
    result = gateway.search_study(question)
    assert result["results"] == [] and "related" not in result
    assert gateway.retrieve_evidence({"study": question})["evidence"] == []
    assert gateway.search_study("一直搅拌会让食盐更快溶解吗？")["results"]


@pytest.mark.parametrize("query,note,expected", [
    ("质量是什么？", "They saw a massive wave.", False),
    ("时间", "Reading is sometimes fun.", False),
    ("物理", "Metaphysics", False),
    ("mass", "Biomass", False),
    ("质量是什么？", "质量的英文是 MASS。", True),
    ("密度", "该值称作density。", True),
    ("物理", "Physics for beginners.", True),
])
def test_english_terms_use_word_boundaries_for_lexical_support(tmp_path, query, note, expected):
    class Vector:
        def __matmul__(self, other):
            return 0.10

    class Encoder:
        def encode(self, text):
            return Vector()

    gateway = opened(tmp_path, ["first.md"])
    (tmp_path / "study/first.md").write_text(note, encoding="utf8")
    gateway.study_backend._encoder = Encoder()
    assert bool(gateway.search_study(query)["results"]) == expected
    assert bool(gateway.retrieve_evidence({"study": query})["evidence"]) == expected


def test_real_weak_match_is_only_a_lead(tmp_path):
    model = os.environ.get("CV_BGE_MODEL_DIR")
    if not model:
        pytest.skip("Needs explicit local BGE model")
    gateway = opened(tmp_path, model=model)
    notes = json.loads((Path(__file__).parent /
                        "fixtures/retrieval/semantic-blind.json").read_text(encoding="utf8"))
    (tmp_path / "study/first.md").write_text(notes["notes"][0], encoding="utf8")
    (tmp_path / "study/second.md").write_text(notes["notes"][4], encoding="utf8")
    found = gateway.search_study(notes["questions"][1][0])
    assert found["results"] == []
    assert found["related"]["source_id"] == "study:first.md"
    assert "related" not in gateway.search_study("以动衬静")


def test_real_local_semantic_retrieval_scope_refresh_redaction_and_abstention(tmp_path):
    model = os.environ.get("CV_BGE_MODEL_DIR")
    if not model:
        pytest.skip("Needs explicit local BGE model")
    gateway = opened(tmp_path, model=model)
    root = tmp_path / "study"
    question = "怎样判断两个三角形完全一样？"
    first = root / "first.md"
    text = "全等三角形判定方法有边边边、边角边、角边角等。 C:\\private\\secret.pdf"
    first.write_text(text, encoding="utf8")
    (root / "second.md").write_text("生物体主要由细胞构成。", encoding="utf8")
    (root / "not-enabled.md").write_text(question, encoding="utf8")
    result = gateway.search_study(question, 1)
    assert result["backend"] == "local-bge"
    assert [x["source_id"] for x in result["results"]] == ["study:first.md"]
    assert "全等" in result["results"][0]["snippet"] and "secret.pdf" not in str(result)
    assert gateway.search_study("古代丝绸之路主要经过哪些国家？")["results"] == []
    assert gateway.retrieve_evidence({"study": question})["evidence"][0]["citation"] == "study:first.md"
    first.write_text("某些动物的细胞没有细胞壁。", encoding="utf8")
    assert gateway.search_study(question)["results"] == []
    first.unlink()
    with pytest.raises(GatewayError, match="STUDY_UNAVAILABLE"):
        gateway.search_study(question)


@pytest.mark.parametrize("installed", [False, True], ids=["source", "installed"])
def test_read_only_semantic_service(tmp_path, installed):
    """Use a new process so imports in the test runner cannot mask a stuck first search."""
    model = os.environ.get("CV_BGE_MODEL_DIR")
    python = os.environ.get("CV_INSTALLED_PYTHON") if installed else sys.executable
    if not model or not python:
        pytest.skip("Needs local BGE model and, for the release probe, an installed package")
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from cognivault.runtime_identity import startup_identity

    opened(tmp_path, model=model, caps=("read", "write", "admin"))
    root = tmp_path / "study"
    (root / "first.md").write_text("全等三角形判定方法有边边边、边角边、角边角等。", encoding="utf8")
    (root / "second.md").write_text("生物体主要由细胞构成。", encoding="utf8")
    env = None if installed else {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    params = StdioServerParameters(command=python, cwd=tmp_path, env=env, args=[
        "-I" if installed else "-P", "-X", "utf8", "-m", "cognivault.transports.mcp_stdio", "--config",
        str(tmp_path / "config.toml"), "--read-only"])

    async def verify():
        with anyio.fail_after(90), (tmp_path / "server.log").open("w", encoding="utf8") as errlog:
            await check(errlog)

    async def check(errlog):
        async with stdio_client(params, errlog=errlog) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                health = (await session.call_tool("health_report", {})).structuredContent
                fingerprint = startup_identity()["startup_source_sha256"]
                assert fingerprint and health["runtime"]["startup_source_sha256"] == fingerprint
                names = {tool.name for tool in (await session.list_tools()).tools}
                assert "search_study" in names and not names.intersection({"create_memory", "initialize_history"})
                response = await session.call_tool("search_study", {"query": "怎样判断两个三角形完全一样？"})
                assert not response.isError
                assert response.structuredContent["results"][0]["source_id"] == "study:first.md"
                assert response.structuredContent["backend"] == "local-bge"

                from cognivault.orchestration.domains import MCPGatewayPort, review_study

                port = MCPGatewayPort(session)

                async def select(packet):
                    row, = packet["results"]
                    return {"citation_key": row["citation_key"], "quote": "边角边"}

                async def replace(packet):
                    (root / "first.md").write_text("另一段全等三角形材料也含边角边。", encoding="utf8")
                    return await select(packet)

                for reviewer, status in [(select, "QUOTE_FOUND"), (replace, "CANDIDATE_MISSING")]:
                    outcome = await review_study(port, "全等三角形", reviewer, limit=1)
                    assert outcome["status"] == status
                with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
                    await port.call("propose_memory_candidate", dict(
                        source_ref="message:" + "0"*64, quote="lesson", subject="self",
                        predicate="goal", value="study", classification="historical_statement",
                        confidence=0.9, basis="synthetic"))
    anyio.run(verify)


@pytest.mark.parametrize("query,note,missing", [
    ("2022年的实际收入是多少？", "2021年的实际收入为九万元。", True),
    ("星期日最低气温是多少？", "周日最高气温达到三十度。", True),
    ("12月份乙班平均成绩如何？", "十二月乙班平均成绩优秀。", False),
    ("甲队跑了几千米？", "乙队跑了两千米。", True),
    ("甲队跑了几千米？", "甲队跑了两千米。", False),
    ("这段河道的深度是多少米？", "河道长度三百米。", True),
    ("历史展览吸引了很多人，外国游客购买纪念品用了多少美元？",
     "历史展览吸引了很多人，现场观众超过五百人。", True),
])
def test_unverified_scope_demotes_even_a_high_similarity_note(query, note, missing):
    from cognivault.study_conditions import QuestionConditions
    assert QuestionConditions.parse(query).missing_target(note) is missing
