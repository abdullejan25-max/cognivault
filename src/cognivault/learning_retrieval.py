"""Bounded bilingual expansion. Study runs its variants in one Gateway call."""
ALIASES = {
    "物理": ("physics",), "目标": ("goal",), "近期学习": ("recent study", "学习"),
    "摩擦力": ("friction", "摩擦"), "摩擦": ("friction",),
    "受力分析": ("force diagram", "受力"), "牛顿第二定律": ("Newton", "F=ma"),
    "加速度": ("acceleration",), "选科": ("chose", "选择"),
}


def study_queries(query: str) -> tuple[str, ...]:
    """Original query first, then at most two distinct Study fallbacks."""
    from .chinese_study import study_rewrites

    variants = (query, *study_rewrites(query), *ALIASES.get(query, ()))
    return tuple(dict.fromkeys(variants))[:3]


def focused(query, function, result_key):
    result = function(query)
    if result[result_key] or result.get("partial") is True: return result
    for alias in ALIASES.get(query.strip(), ())[:2]:
        result = function(alias)
        if result[result_key] or result.get("partial") is True: return result
    return result
