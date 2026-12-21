"""Conservative checks for explicitly stated conditions in Chinese study notes."""
from dataclasses import dataclass
import re
import unicodedata


# Only named quantities with unambiguous spellings. Do not guess the quantity
# from an arbitrary noun before a verb, or infer a cause from an observation.
_QUANTITIES = (
    "光照强度", "溶解度", "电阻率", "摩擦力", "加速度", "反应速率", "蒸发速度",
    "温度", "水量", "压强", "气压", "体积", "浓度", "质量", "密度", "湿度", "风速",
    "电压", "电流", "电阻", "功率", "频率", "振幅", "音调", "响度", "拉力", "速度",
    "周期", "半径", "直径", "长度", "面积", "价格", "收入", "成本", "产量",
    "深度", "高度", "速率", "利润", "费用", "线速度", "角速度", "方差", "标准差", "平均数", "中位数",
)
_Q = "(?:" + "|".join(_QUANTITIES) + ")"
_NAME = re.compile(_Q)
_FIXED = re.compile(
    rf"({_Q}(?:[和与及、]{_Q})*)(?:等条件|大小)?(?:都|均|仍)?(?:保持|维持)?"
    r"(?:不变|恒定|一致|相同|固定|一定(?=[，,。时下的]))"
    rf"|(?:固定|相同的?|一定的?|恒定的?)({_Q})"
)
_CHANGE = re.compile(
    rf"(?<![不未没无勿])(?:改变|提高|升高|降低|增大|减小|增加|减少|缩小|加大|调节)({_Q})"
    rf"|(?:更高|更低|更大|更小)的({_Q})"
    rf"|({_Q})(?:逐渐|继续|突然|都)?(?:升高|降低|增大|减小|增加|减少|变大|变小|增强|减弱|加倍)"
    r"(?!吗|么|呢|[？?])"
)
_SHORTHAND = {"恒温": "温度", "恒压": "压强", "恒容": "体积",
              "升温": "温度", "降温": "温度", "加压": "压强", "减压": "压强"}
_SHORT_CHANGE = re.compile(r"(?<![没未不])(?:升温|降温|加压|减压)")
_RELATION = re.compile(rf"({_Q})[与和跟]({_Q})(?:有何|有什么|的|存在什么)?关系")
_OUTCOME = re.compile(rf"({_Q})(?:将|会|又)?(?:怎样|如何|怎么|有什么)(?:变|发生变化)")
_QUESTION_CLAUSE = re.compile(
    r"(?:是否|会不会|能否|会否)[^，,。；;]*$|(?:^|[，,。；;])[^，,。；;]*(?:吗|么)[？?。]*$"
)
_RANGE = re.compile(rf"({_Q})从\s*[-\d.]+[^，。；？]{{0,6}}?(?:调到|变为|增至|减至|升至|降至|改为|变成)")
_DATE = re.compile(r"第([零一二三四五六七八九十百\d]+)(天|周|年|次|轮|小时)")
_DIGITS = str.maketrans("零一二三四五六七八九", "0123456789")
_SEASON = re.compile(r"春分|秋分|夏至|冬至")
_QUOTED = re.compile(r'[“「『《"]([^”」』》"\n]{2,60})[”」』》"]')
_ENGLISH = re.compile(r"(?<![a-z])[a-z]{2,}(?: +[a-z]{2,})+(?![a-z])")
_UNITS = (r"摄氏度|°c|度|千米|公里|厘米|毫米|米|毫秒|秒钟?|分钟|小时|千克|公斤|毫克|克|"
          r"毫升|升|千瓦|瓦|伏特|安培|焦耳|字节|元|%")
_MEASUREMENT = re.compile(
    rf"(?<![\d.几少])(-?\d+(?:\.\d+)?|[零一二三四五六七八九十百千万点两]+?)\s*({_UNITS})")
_REQUESTED_UNIT = re.compile(rf"(?:多少|几)\s*({_UNITS})")
_UNIT_ALIASES = {"摄氏度": "度", "°c": "度", "秒钟": "秒", "公斤": "千克", "公里": "千米"}
_PROPERTY = re.compile(r"(没有|不含有?|含有|具有|存在|不存在)([\u3400-\u9fff]{2,4})")
_SURFACE = re.compile(r"地表温度|路面温度|地面温度")
_AIR = re.compile(r"气温|空气温度")
_OPERATIONS = (
    re.compile(r"乘以|乘上|扩大到|缩小到|除以"),
    re.compile(r"加上|减去|增加同样|减少同样|加同一个|减同一个"),
)


# A time, named group or statistic can change the answer even when most
# words are identical. Demote incomplete matches; a conversion or deduction
# may still be possible. These checks never promote a passage to evidence.
_SCOPE = re.compile(
    r"(?<!\d)\d{4}年|(?:[一二三四五六七八九十]{1,2}|(?<!\d)\d{1,2})月份?"
    r"|(?:周|星期|礼拜)[一二三四五六日天]|[春夏秋冬]季"
    r"|[甲乙丙丁戊己庚辛壬癸](?:组|队|班|瓶|校|车)|[东西南北]侧"
    r"|最高|最低|最大|最小|平均|中位数"
)
_FOCUS = re.compile(rf"({_Q})(?:又|各|分别)?(?:为|是|有|相差|等于)?(?:多少|几|多大|多高)")
_QUESTION = re.compile(r"多少|哪(?!儿)|(?<!为)什么|谁|几[个种条次名分秒处]")
_FILLER = re.compile(r"为什么|什么|多少|哪一?|几[个种条次名处分秒]|[的了是在有和与就中把对又还都这那吗呢么啊着]")


_STATS = {"最大", "最小", "平均", "中位数"}


def _scope(text: str) -> set[str]:
    tags = set()
    for tag in _SCOPE.findall(text):
        tag = tag.replace("星期", "周").replace("礼拜", "周").replace("周天", "周日")
        if tag.endswith(("月", "月份")):
            tag = _digits(tag.rstrip("份月")) + "月"
        tags.add({"最低": "最小", "最高": "最大"}.get(tag, tag))
    return tags


def _unmatched_question(text: str, passage: str) -> bool:
    # Long contextual questions can score highly on the introduction alone.
    # Check the actual question separately, ignoring common function words.
    # Only score the final clause of a sentence. A following explanation
    # may supply the anchor missing from a subordinate clause.
    for sentence in re.split(r"[。；;？?！!]", text):
        _, separator, clause = sentence.replace(",", "，").rpartition("，")
        if not separator:
            continue
        if not _QUESTION.search(clause):
            continue
        focus = set(re.findall(r"[\u3400-\u9fff]", _FILLER.sub("", clause)))
        if len(focus) >= 9 and len(focus.intersection(passage)) * 3 < len(focus):
            return True
    return False


def _digits(text: str) -> str:
    # Normalize the common small numerals only. Preserve longer forms verbatim.
    digits = text.translate(_DIGITS).replace("点", ".").replace("两", "2")
    whole, dot, fraction = digits.partition(".")
    if re.fullmatch(r"\d?十\d?", whole):
        tens, ones = whole.split("十")
        whole = (tens or "1") + (ones or "0")
    return whole + dot + fraction


def _ordinals(text: str) -> dict[str, set[str]]:
    values = {}
    for number, unit in _DATE.findall(text):
        values.setdefault(unit, set()).add(_digits(number))
    return values


def _measurements(text: str) -> dict[str, set[str]]:
    values = {}
    for number, unit in _MEASUREMENT.findall(text.casefold()):
        values.setdefault(_UNIT_ALIASES.get(unit, unit), set()).add(_digits(number))
    if "百分之" in text:
        values.setdefault("%", set())
    return values


def _properties(text: str) -> dict[str, set[bool]]:
    result = {}
    for prefix, name in _PROPERTY.findall(text):
        name = re.split("[的时]", name, maxsplit=1)[0]
        if len(name) >= 2:
            result.setdefault(name, set()).add(prefix.startswith(("没", "不")))
    return result


def _temperature_sources(text: str) -> set[str]:
    return {name for name, pattern in (("surface", _SURFACE), ("air", _AIR))
            if pattern.search(text)}


def _changed(text: str) -> set[str]:
    names = {match[match.lastindex] for match in _CHANGE.finditer(text)}
    names.update(_RANGE.findall(text))
    return names | {_SHORTHAND[s] for s in _SHORT_CHANGE.findall(text)}


def _fixed(text: str) -> set[str]:
    names = {name for match in _FIXED.finditer(text) for name in _NAME.findall(match[0])}
    return names | {_SHORTHAND[s] for s in ("恒温", "恒压", "恒容") if s in text}


@dataclass(frozen=True)
class QuestionConditions:
    premise: str
    changes: frozenset[str]
    controls: frozenset[str]
    targets: frozenset[str]
    dates: dict[str, set[str]]
    measurements: dict[str, set[str]]
    units: frozenset[str]
    literals: frozenset[str]
    query: str
    scope: frozenset[str]

    @classmethod
    def parse(cls, query: str):
        # A question about the outcome can be answered by "it stays constant".
        # Only treat an explicit intervention as a changed input.
        query = unicodedata.normalize("NFKC", query).replace("水温", "温度")
        premise = _QUESTION_CLAUSE.sub("", query)
        changes, controls = _changed(premise), _fixed(premise)
        targets = set(_OUTCOME.findall(query)) | set(_FOCUS.findall(query))
        for pair in _RELATION.findall(query):
            targets.update(pair)
        if "周期" in query:
            targets.add("周期")
        literals = set(_QUOTED.findall(query.casefold())) | set(_ENGLISH.findall(query.casefold()))
        units = {_UNIT_ALIASES.get(u, u) for u in _REQUESTED_UNIT.findall(query.casefold())}
        if "百分之几" in query or "百分之多少" in query:
            units.add("%")
        return cls(premise, frozenset(changes - controls - targets),
                   frozenset(controls - changes - targets), frozenset(targets),
                   _ordinals(query), _measurements(query), frozenset(units), frozenset(literals),
                   query, frozenset(_scope(query)))

    def conflicts(self, passage: str) -> bool:
        if self.dates:
            observed = _ordinals(passage)
            if any(unit in observed and values.isdisjoint(observed[unit])
                   for unit, values in self.dates.items()):
                return True
        seasons = set(_SEASON.findall(self.premise))
        if seasons and _SEASON.search(passage) and seasons.isdisjoint(_SEASON.findall(passage)):
            return True
        expected = _properties(self.premise)
        if expected:
            observed = _properties(passage)
            if any(expected[key].isdisjoint(observed[key]) for key in expected.keys() & observed.keys()):
                return True
        requested = _temperature_sources(self.premise)
        if requested:
            measured = _temperature_sources(passage)
            if measured and requested.isdisjoint(measured):
                return True
        if not (self.changes or self.controls):
            return False
        # Mixed passages often describe both a control and an experimental group.
        passage = passage.replace("水温", "温度")
        fixed, changed = _fixed(passage), _changed(passage)
        return bool(self.changes.intersection(fixed - changed)
                    or self.controls.intersection(changed - fixed))

    def missing_target(self, passage: str) -> bool:
        passage = unicodedata.normalize("NFKC", passage).replace("水温", "温度")
        if self.scope:
            observed = _scope(passage)
            missing = self.scope - observed
            if missing - _STATS or (missing and observed & _STATS):
                return True
        if _unmatched_question(self.query, passage):
            return True
        if self.dates:
            observed = _ordinals(passage)
            if any(unit in observed and not values.issubset(observed[unit])
                   for unit, values in self.dates.items()):
                return True
        # A matching topic alone does not support a quotation or a particular
        # measurement. Leave possible calculations and conversions as leads.
        if self.literals or self.units or self.measurements:
            normalized = unicodedata.normalize("NFKC", passage).casefold()
            if any(literal not in normalized for literal in self.literals):
                return True
            observed = _measurements(normalized)
            if not self.units.issubset(observed):
                return True
            if any((unit in observed or self.units) and not values.issubset(observed.get(unit, set()))
                   for unit, values in self.measurements.items()):
                return True
        scale, shift = _OPERATIONS
        if scale.search(self.premise) and shift.search(passage) and not scale.search(passage):
            return True
        return bool(self.targets and not self.targets.issubset(_NAME.findall(passage)))
