"""Offline Chinese query rewriting and sparse concept ranking for Study."""
import math
import re
import unicodedata

from .contracts import SafeStudyResult


# Longest-match segmentation. Definitions and translations share a concept.
# Related quantities belong in _CONTEXT, never as interchangeable search terms.
_EQUIVALENTS = {
    "密度": ("density", "单位体积的质量", "单位体积物质的质量", "质量与体积的比值", "质量除以体积"),
    "质量": ("mass",),
    "体积": ("volume",),
    "惯性": ("inertia", "保持原有运动状态的性质", "保持原来运动状态的性质",
           "物体保持原有运动状态的性质", "物体保持原来运动状态的性质"),
    "运动状态": ("state of motion",),
    "加速度": ("acceleration", "速度的变化率", "速度变化率"),
    "速度": ("velocity",),
    "时间": ("time",),
    "摩擦力": ("friction",),
    "压强": ("pressure", "单位面积受到的压力"),
    "压力": ("压力大小",),
    "受力面积": ("接触面积",),
    "分数": ("fraction",),
    "分母": ("denominator",),
    "分子": ("numerator",),
    "异分母": ("分母不同的", "不同分母的", "分母不一样的"),
    "相加": ("加法", "求和"),
    "相减": ("减法", "求差"),
    "通分": ("统一分母", "化为同分母", "化成同分母"),
    "勾股定理": ("Pythagorean theorem", "毕达哥拉斯定理"),
    "氢氧化钠": ("烧碱", "苛性钠", "NaOH"),
    "光合作用": ("photosynthesis",),
}
_CONTEXT = {
    "密度": {"质量", "体积"},
    "压强": {"压力", "受力面积"},
    "加速度": {"速度", "时间"},
    "惯性": {"运动状态"},
    "通分": {"分母", "分数"},
}
_CONCEPT = {
    word.casefold(): concept
    for concept, aliases in _EQUIVALENTS.items()
    for word in (concept, *aliases)
}
_WORDS = re.compile("(" + "|".join(
    re.escape(word) if not word.isascii() else rf"(?<![a-z]){re.escape(word)}(?![a-z])"
    for word in sorted(_CONCEPT, key=len, reverse=True)
) + ")")
_HAN = re.compile(r"[\u3400-\u9fff]")
_CANONICAL = re.compile("|".join(sorted(_EQUIVALENTS, key=len, reverse=True)))
_QUESTION = re.compile(r"为什么|(?:应该|该)?(?:如何|怎么|怎样)(?:计算|理解|求出|算|求)?")
_CONNECTORS = {"和", "与", "及", "计算", "求", "来计算", ","}
_REQUEST = re.compile(
    r"^(?:(?:你)?(?:能不能|能否|可以|能|麻烦|请)?(?:给我|跟我|帮我)?"
    r"(?:讲讲|说说|解释一下|解释|介绍一下|告诉我|问一下|问问|请问)|我想问(?:一下|问)?|请问)[ ,]*"
)
_ENDING = re.compile(r"(?:来着|呢|吗|呀|啊|呗|嘛|吧|啦|哇)+$")


def _spoken_phrases(text: str) -> str:
    """Split at question frames. The remaining phrases must ALL match."""
    text = _REQUEST.sub("", _ENDING.sub("", text))
    text = re.sub(r"^(?:咱们|我们)(?:在做|做|在)?", "", text)
    text = re.sub(r"^(?:为什么|为啥)?(?:有些|有的)(?=.{2,})", "", text)
    text = text.replace("的时候", " ")
    text = re.sub(r"(?<=时)(?=[\u3400-\u9fff]{2,}(?:咋|怎么|如何))", " ", text)
    text = re.sub(r"(?:为啥|为什么)(?:要|得|需要)?", " ", text)
    text = re.sub(r"(?:咋|怎么)(?:算|求|做|找|计算)?$", "", text)
    text = re.sub(r"(?:什么地方|哪里|哪儿|什么时候)$", "", text)
    text = re.sub(r"(?:到底|究竟|能不能取|能取|可不可以取|可以取)", " ", text)
    text = re.sub(r"(?:使用|用)(?:之)?前(?:要|应该)?做(?:啥|什么)准备$", " 使用前", text)
    # In an A-not-A question the repeated verb marks a question. A plain
    # negative predicate such as “不能直接相加” must remain intact.
    text = re.sub(r"([\u3400-\u9fff])不\1", r" \1", text)
    return re.sub(r"[ ,]+", " ", text).strip()


def study_rewrites(query: str) -> tuple[str, ...]:
    """At most two bounded fallbacks. Unknown qualifiers stay attached."""
    if not _HAN.search(query):
        return ()
    text = unicodedata.normalize("NFKC", query).casefold().strip(" ?!。")
    # Do not reinterpret QMD quotes, exclusions, identifiers or formula syntax.
    if not re.fullmatch(r"[\u3400-\u9fffa-z0-9 ,]+", text):
        return ()
    spoken = _spoken_phrases(text)
    text = _REQUEST.sub("", text)
    text = re.sub(r"^(?:什么是|什么叫做?|何为)", "", text)
    text = _ENDING.sub("", text)
    text = re.sub(r"(?:(?:之前|前)要做什么|是什么意思|指的是什么|是什么|叫什么|怎么做)$", "", text)
    text = _QUESTION.sub("", text)
    text = re.sub(r"(?:的)?(?:计算公式|定义|含义|公式)$", "", text).strip()
    text = re.sub(r"^(?:物体|物质)的(?=密度$|加速度$|惯性$)", "", text)
    text = re.sub(r"^两个(?=(?:分母不同的|不同分母的|分母不一样的|异分母)分数)", "", text)
    if not 2 <= len(text) <= 500:
        return ()
    words = [word.strip() for word in _WORDS.split(text) if word.strip()]
    if len(words) > 1 and words[0] in {"已知", "根据", "用", "通过"}:
        words.pop(0)
    words = [word for i, word in enumerate(words)
             if not (0 < i < len(words) - 1 and word in _CONNECTORS)]
    if any(word not in _CONCEPT for word in words):
        # In particular, retain the whole qualifier in 人口密度 or 惯性系,
        # and the entire proposition when asking why something is forbidden.
        # Preserve distinct clauses and unknown qualifiers; never keep only
        # the most familiar noun. Prefer the normalised question for speed.
        options = (spoken, text) if spoken != query.strip(" ?!。？！") else (text, spoken)
        return tuple(dict.fromkeys(s for s in options
                                   if s != query and "," not in s
                                   and 2 <= len(s) <= 500 and any(len(w) >= 2 for w in s.split())))

    concepts = [_CONCEPT[word] for word in words]
    alternatives = [" ".join(words)]
    if "异分母" in concepts and {"相加", "相减"}.intersection(concepts):
        # Adding/subtracting unlike fractions needs a common denominator.
        alternatives.append(" ".join("通分" if c == "异分母" else c for c in concepts))
    elif len(words) == 1 and text == concepts[0]:
        alternatives.append(_EQUIVALENTS[text][0].casefold())
    else:
        alternatives.append(" ".join(concepts))
    return tuple(q for q in dict.fromkeys(alternatives) if q != query and len(q) <= 500)


# Closely related concepts often have high embedding similarity. A passage
# about the other member alone is not a match. This list is intentionally
# small: related concepts which can coexist are not general antonyms.
_DISTINCT = (("串联", "并联"), ("直流电", "交流电"), ("凸透镜", "凹透镜"), ("响度", "音调"),
             ("平行", "垂直"), ("角速度", "线速度"),
             ("动滑轮", "定滑轮"), ("有丝分裂", "减数分裂"),
             ("等差数列", "等比数列"), ("吸热反应", "放热反应"))
_NON_TERM = re.compile(r"非(?!常|但|要|得)([\u3400-\u9fff]{2})")
_YES_NO = re.compile(r"是否|能否|会不会|能不能|可否|可不可以")
_TARGET = re.compile(r"的([\u3400-\u9fff]{2,12}?)(?:吗|呢)?[？?。!！]*$")


def conflicting_concept(query: str, passage: str) -> bool:
    for a, b in _DISTINCT:
        if (a in query and b in passage and a not in passage
                or b in query and a in passage and b not in passage):
            return True
    for term in _NON_TERM.findall(query):
        if term in passage and "非" + term not in passage:
            return True
    for term in _NON_TERM.findall(passage):
        if term in query and "非" + term not in query and term not in passage.replace("非" + term, ""):
            return True
    return False


def missing_question_target(query: str, passage: str) -> bool:
    """Keep a yes/no question's explicit final noun as a minimum support check."""
    if not _YES_NO.search(query):
        return False
    target = _TARGET.search(query)
    return bool(target and target[1][-2:] not in passage)


def _features(text: str) -> set[str]:
    text = unicodedata.normalize("NFKC", text).casefold()
    # A definition can express both a concept and its component quantities.
    return {_CONCEPT[word] for word in _WORDS.findall(text)} | set(_CANONICAL.findall(text))


def rank_study_hits(query: str, hits: list[SafeStudyResult]) -> list[SafeStudyResult]:
    """Combine binary concept cosine with native reciprocal rank, preserving scores."""
    if len(hits) < 2:
        return hits
    concepts = _features(query)
    if "异分母" in concepts and {"相加", "相减"}.intersection(concepts):
        concepts.add("通分")
    desired = concepts.union(*(_CONTEXT.get(c, set()) for c in concepts))
    if not desired:
        return hits

    def score(item):
        rank, hit = item
        found = _features(hit.title + " " + hit.snippet)
        similarity = len(found & desired) / math.sqrt(len(found) * len(desired)) if found else 0.0
        return similarity + 0.25 / rank

    return [hit for _, hit in sorted(enumerate(hits, 1), key=score, reverse=True)]
