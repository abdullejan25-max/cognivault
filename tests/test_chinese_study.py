"""Chinese Study search through Gateway, with authored data only."""
import json
import os
from contextlib import contextmanager
from pathlib import Path
import sys

import pytest

from cognivault.contracts import BackendStudyHit, GatewayError
from cognivault.gateway import Gateway
from test_search_study import _gateway
from test_study_qmd import FakeRunner, _backend, _hit, _runtime, _study


QUESTIONS = [
    ("为什么分母不能直接相加", "equal-parts.md"),
    ("异分母分数相加之前要做什么", "fractions.md"),
    ("密度怎么计算", "density.md"),
    ("什么是惯性", "inertia.md"),
    ("请问，单位体积的质量叫什么？", "density.md"),
    ("物体保持原有运动状态的性质是什么？", "inertia.md"),
    ("两个分母不同的分数怎样相加？", "fractions.md"),
    ("怎样计算物质的密度？", "density.md"),
]
ABSENT = [
    "什么是高山气候？", "为什么分母不能直接相乘", "什么是人口密度",
    "什么是惯性系", "不包含质量的密度是什么", "什么不是惯性",
    "密度怎么计算 p15_no_match", '什么是"惯性" -velocity',
]


class AuthoredLexicalBackend:
    """Ordered phrase-AND stand-in for the platform-specific QMD process."""
    name = "synthetic"

    def __init__(self, rows):
        self.rows = rows

    def search(self, query, limit):
        return [
            BackendStudyHit("Study", text, "raw", path, score)
            for path, text, score in self.rows
            if all(term.casefold() in text.casefold() for term in query.split())
        ][:limit]


@pytest.fixture
def lessons(tmp_path):
    manifest = Path(__file__).parent / "fixtures/retrieval/manifest.json"
    rows = [(item["id"].removeprefix("study:"), item["text"], 0.5)
            for item in json.loads(manifest.read_text(encoding="utf-8"))["candidates"]["study"]]
    gateway = _gateway(tmp_path, AuthoredLexicalBackend(rows))
    for path, text, _ in rows:
        (gateway.config.study_root / path).write_text(text, encoding="utf-8")
    return gateway


@pytest.mark.parametrize("query, expected", QUESTIONS)
def test_natural_question_recovers_source_in_first_place(lessons, query, expected):
    rows = lessons.search_study(query, 5)["results"]
    assert [row["source_path"] for row in rows[:1]] == [expected]


@pytest.mark.parametrize("query", ABSENT)
def test_unknown_terms_negation_and_constraints_do_not_broaden(lessons, query):
    assert lessons.search_study(query)["results"] == []


@pytest.mark.parametrize("formula", ["密度 density = mass / volume", "密度等于质量除以体积"])
def test_formula_context_beats_higher_lexical_rank_and_preserves_raw_score(tmp_path, formula):
    rows = [
        ("art.md", "图案密度和颜色的搭配", 0.95),
        ("lesson.md", formula, 0.45),
    ]
    gateway = _gateway(tmp_path, AuthoredLexicalBackend(rows))
    (gateway.config.study_root / "art.md").touch()
    hits = gateway.search_study("密度的计算公式是什么？", 2)["results"]
    assert [(hit["source_path"], hit["score"]) for hit in hits] == [
        ("lesson.md", 0.45), ("art.md", 0.95),
    ]
    # Literal hits keep native rank, even if the question happens to be Chinese.
    assert gateway.search_study("密度", 1)["results"][0]["source_path"] == "art.md"


@pytest.mark.parametrize("query,text", [
    ("我想问一下，溶液的浓度咋算呀？", "求溶液的浓度时要注意单位。"),
    ("咱们做蒸馏的时候，为啥得使用冷凝管呢？", "蒸馏操作中需要使用冷凝管。"),
    ("请讲讲，有的函数为啥不存在反函数啊？", "有些函数不存在反函数。"),
    ("能不能跟我讲讲，导体到底导不导电啊？", "导体可以导电。"),
    ("非负整数能取零吗？", "非负整数包括零。"),
    ("日全食发生在什么地方来着？", "日全食发生在月球的本影区域。"),
    ("请解释一下烧碱是什么", "氢氧化钠的性质"),
    ("怎么理解勾股定理？", "Pythagorean theorem"),
    ("请问什么是光合作用？", "植物通过光合作用制造有机物"),
    ("请问Ｆｒｉｃｔｉｏｎ是什么意思？", "friction"),
])
def test_rewrites_also_apply_outside_original_topics(tmp_path, query, text):
    gateway = _gateway(tmp_path, AuthoredLexicalBackend([("lesson.md", text, 0.7)]))
    hits = gateway.search_study(query, 1)["results"]
    assert [hit["source_id"] for hit in hits] == ["study:lesson.md"]


@pytest.mark.parametrize("query,text", [
    ("已知压力和受力面积，怎么求压强？", "压强是压力与受力面积的比值"),
    ("怎样根据质量与体积计算密度？", "密度等于质量除以体积"),
    ("分母为什么不能直接相加？", "分母不能直接相加"),
    ("加速度应该怎么计算？", "加速度的物理意义"),
    ("请问，压强该怎么算？", "压强的计算方法"),
])
def test_question_words_and_connectors_preserve_all_topic_terms(tmp_path, query, text):
    gateway = _gateway(tmp_path, AuthoredLexicalBackend([("lesson.md", text, 0.7)]))
    assert gateway.search_study(query)["results"]


@pytest.mark.parametrize("query", [
    "质量和时间怎么计算密度", "怎样根据体积和质量计算人口密度", "已知质量和体积，怎么求电荷密度",
    "什么是惯性定律", "密度的测量误差怎么计算", "什么是质量 -体积",
])
def test_a_shared_subject_cannot_replace_a_missing_qualifier(lessons, query):
    assert lessons.search_study(query)["results"] == []


@pytest.mark.parametrize("question", [
    "你能讲讲滑轮到底省不省时间吗？", "滑轮是谁发明的呀？",
    "为啥滑轮不省力？", "滑轮的效率能取零吗？",
])
def test_colloquial_questions_keep_unknown_constraints(tmp_path, question):
    gateway = _gateway(tmp_path, AuthoredLexicalBackend([("lesson.md", "滑轮确实可以省力", 0.7)]))
    assert gateway.search_study(question)["results"] == []


def test_rewrite_stops_on_missing_source_and_never_backfills(tmp_path):
    config, _ = _study(tmp_path)
    missing = FakeRunner(json.dumps([_hit("qmd://studyvault/missing.md")]))
    runners = iter([FakeRunner(), missing, FakeRunner(json.dumps([_hit()]))])
    gateway = Gateway(config, _backend(config, lambda *a, **kw: next(runners)(*a, **kw)))
    result = gateway.search_study("什么是惯性", 2)
    assert result["partial"] and result["unavailable_source_count"] == 1
    assert result["results"] == []


def test_rewritten_hit_cannot_skip_source_validation(tmp_path):
    config, _ = _study(tmp_path)
    bad = FakeRunner(json.dumps([_hit("qmd://studyvault/../outside.md")]))
    runners = iter([FakeRunner(), bad])
    gateway = Gateway(config, _backend(config, lambda *a, **kw: next(runners)(*a, **kw)))
    with pytest.raises(GatewayError) as error:
        gateway.search_study("密度怎么计算")
    assert error.value.code == "OUTSIDE_ALLOWLIST"


def test_chinese_retries_do_not_restart_qmd_timeout(tmp_path, monkeypatch):
    import time
    config, _ = _study(tmp_path)
    now = 100.0

    def slow_runner(*args, **kwargs):
        nonlocal now
        now += 10
        return FakeRunner()(*args, **kwargs)

    monkeypatch.setattr(time, "monotonic", lambda: now)
    with pytest.raises(GatewayError) as error:
        Gateway(config, _backend(config, slow_runner)).search_study("什么是惯性")
    assert error.value.code == "BACKEND_TIMEOUT"


def test_rewrites_share_one_disposable_snapshot_and_budget(tmp_path, monkeypatch):
    import time
    config, _ = _study(tmp_path)
    runtime = _runtime(tmp_path)
    opened, closed, budgets = [], [], []
    now = 100.0

    @contextmanager
    def snapshot():
        opened.append(True)
        yield runtime
        closed.append(True)

    def process(*args, **kwargs):
        nonlocal now
        budgets.append(kwargs["timeout"])
        now += 4
        return FakeRunner("[]" if len(budgets) == 1 else json.dumps([_hit()]))(*args, **kwargs)

    monkeypatch.setattr(time, "monotonic", lambda: now)
    gateway = Gateway(config, _backend(config, process, runtime_provider=snapshot))
    assert gateway.search_study("什么是惯性")["results"]
    assert opened == closed == [True]
    assert budgets == [9.0, 5.0]


def test_existing_study_alias_works_through_direct_gateway(tmp_path):
    gateway = _gateway(tmp_path, AuthoredLexicalBackend([("lesson.md", "Physics", 0.7)]))
    hits = gateway.search_study("物理", 1)["results"]
    assert [hit["source_id"] for hit in hits] == ["study:lesson.md"]


def test_evidence_bundle_does_not_repeat_study_aliases_on_empty_search(tmp_path):
    config, _ = _study(tmp_path)
    runner = FakeRunner()
    result = Gateway(config, _backend(config, runner)).retrieve_evidence({"study": "摩擦力"})
    assert result["evidence"] == []
    assert [argv[-1] for argv, _ in runner.calls] == ["摩擦力", "friction", "摩擦"]


def test_real_qmd_chinese_questions_in_owned_fixture():
    node, cli = os.environ.get("P15_TEST_QMD_NODE"), os.environ.get("P15_TEST_QMD_CLI")
    if not node or not cli:
        pytest.skip("Requires explicit Node and QMD paths")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import retrieval_runner as runner
    manifest, _, digest = runner.load_fixture()
    root, token = runner.create_root(digest)
    state = runner.prepare(root, token, manifest, digest, node, cli)
    assert state["qmd_ready"], state.get("qmd_setup_error")
    gateway = runner.gateway_for(root, state)
    actual = {
        query: [row["source_path"] for row in gateway.search_study(query, 10)["results"][:1]]
        for query, _ in QUESTIONS
    }
    assert actual == {query: [path] for query, path in QUESTIONS}
    for query in ABSENT:
        assert gateway.search_study(query, 10)["results"] == [], query
