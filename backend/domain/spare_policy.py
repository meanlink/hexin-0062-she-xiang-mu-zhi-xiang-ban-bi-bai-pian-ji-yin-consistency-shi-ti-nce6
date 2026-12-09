"""备用片借用的纯领域策略：资格判定与并发配片裁决。

业务规则（题面）：
* 试敲都清晰，唯一资格条件是低频差不超过夹座约定限值；
* 限值 8 个百分点为含限值：delta == limit 压线合格，delta > limit 超一点即排除；
* 早课班要整对（left+right 两片），晚课 A 班缺左边，晚课 B 班缺右边；
* 库里只有一对备用片；能配齐就至少配齐一班（liveness）；
* 同一片只许诺给一个班（no double booking）。
"""

# 班级 -> 申请的片边（顺序即整对班的取片顺序）
CLASS_NEEDS: dict[str, tuple[str, ...]] = {
    "morning": ("left", "right"),
    "evening_a": ("left",),
    "evening_b": ("right",),
}
CLASS_ORDER = ("morning", "evening_a", "evening_b")
ALL_PIECES = ("left", "right")


def evaluate_eligibility(delta_ratio: float, limit_ratio: float) -> tuple[bool, str | None]:
    """含限值判定：delta <= limit 合格。浮点先按 6 位小数（百分点 4 位）规整。"""
    delta = round(float(delta_ratio), 6)
    limit = round(float(limit_ratio), 6)
    if delta <= limit:
        return True, None
    return False, "bass_delta_over_limit"


def decide_allocation(applications: list[dict]) -> dict[str, list[str]]:
    """对一轮内已到齐的申请做确定性裁决。

    入参为 dict 列表，每项含 ``class_role`` 与 ``eligible``。
    返回 ``{class_role: [granted pieces]}``；未配齐/不合格的班为空列表。

    裁决规则（确定性优先级，满足全部硬性约束）：
    1. 早课班合格即许诺整对——它只有拿到两片才算配齐，且按叙述/课时顺序优先；
    2. 早课班不合格（或未申请）时，晚课 A 合格取左边、晚课 B 合格取右边，
       两边需求互不冲突，可同时配齐；
    3. 只要存在任一合格申请，至少一个班被配齐（liveness）；
    4. 晚课 A 只需左、晚课 B 只需右，结构上不可能争抢同一片，
       再加上早课整对的排他性，同一片绝不会许诺给两个班。
    """
    by_role = {
        app["class_role"]: app
        for app in applications
        if app.get("class_role") in CLASS_NEEDS
    }
    grants: dict[str, list[str]] = {role: [] for role in CLASS_ORDER}

    morning = by_role.get("morning")
    if morning is not None and morning["eligible"]:
        grants["morning"] = list(CLASS_NEEDS["morning"])
        return grants

    for role in ("evening_a", "evening_b"):
        app = by_role.get(role)
        if app is not None and app["eligible"]:
            grants[role] = list(CLASS_NEEDS[role])
    return grants
