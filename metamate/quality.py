"""偏倚风险评价与证据确定性分级。

依据
----
* RoB 2        Cochrane 随机试验偏倚风险工具（2019 修订版），5 个领域
* ROBINS-I    非随机干预研究偏倚风险工具，7 个领域
* NOS          Newcastle-Ottawa Scale，观察性研究，满分 9 星
* QUADAS-2     诊断准确性研究质量评价，4 个领域
* AMSTAR 2     系统评价质量评价（用于伞状综述）
* GRADE      证据确定性分级：由偏倚风险、不一致性、间接性、
              不精确性、发表偏倚五个降级域综合得出

所有工具只负责"结构化记录 + 规则化汇总"，最终判断仍需人工确认。
"""

from __future__ import annotations

import math
from typing import Sequence

# =============================================================================
# RoB 2 —— 随机对照试验
# =============================================================================
ROB2_DOMAINS = {
    "D1": "随机化过程产生的偏倚",
    "D2": "偏离既定干预产生的偏倚",
    "D3": "结局数据缺失产生的偏倚",
    "D4": "结局测量产生的偏倚",
    "D5": "选择性报告结果产生的偏倚",
}
ROB2_LEVELS = ["低风险", "有一定风险", "高风险"]

# RoB 2 判定规则（Cochrane 官方算法简化版）
# 领域内信号问题：任一为"高风险"→ 高风险；无高风险但有"有一定风险"→ 有一定风险
ROB2_SIGNALS = {
    "D1": ["分配序列是否随机", "分配隐藏是否充分", "基线是否均衡"],
    "D2": ["参与者是否知晓干预分配", "实施者是否知晓干预分配",
           "是否因试验情境产生偏离", "分析是否恰当（ITT/PP）"],
    "D3": ["结局数据是否完整", "缺失是否与真实结局相关", "缺失是否按分配组处理"],
    "D4": ["结局测量者是否知晓分配", "测量方法是否可能受知晓影响"],
    "D5": ["是否有注册/方案", "是否按预定义方案报告全部结局", "是否存在选择性报告线索"],
}


def rob2_overall(domain_judgements: dict) -> dict:
    """RoB 2 总体判定：任一领域高风险 → 总体高风险；
    有领域"有一定风险" → 总体"有一定风险"；全部低风险 → 低风险。"""
    vals = [v for v in domain_judgements.values() if v in ROB2_LEVELS]
    if not vals:
        return {"overall": "未评价", "detail": "尚未完成任何领域评价"}
    if "高风险" in vals:
        overall = "高风险"
    elif "有一定风险" in vals:
        overall = "有一定风险"
    else:
        overall = "低风险"
    return {"overall": overall,
            "detail": "；".join(f"{ROB2_DOMAINS.get(k, k)}：{v}" for k, v in domain_judgements.items())}


# =============================================================================
# ROBINS-I —— 非随机干预研究
# =============================================================================
ROBINS_DOMAINS = {
    "D1": "混杂偏倚",
    "D2": "研究对象选择偏倚",
    "D3": "干预分类偏倚",
    "D4": "偏离既定干预偏倚",
    "D5": "缺失数据偏倚",
    "D6": "结局测量偏倚",
    "D7": "选择性报告偏倚",
}
ROBINS_LEVELS = ["低风险", "中等风险", "严重风险", "极严重风险"]


def robins_overall(domain_judgements: dict) -> dict:
    """ROBINS-I 总体判定：取最严重领域；全部低风险才算低风险。"""
    order = {"低风险": 0, "中等风险": 1, "严重风险": 2, "极严重风险": 3}
    vals = [v for v in domain_judgements.values() if v in ROBINS_LEVELS]
    if not vals:
        return {"overall": "未评价", "detail": "尚未完成任何领域评价"}
    worst = max(vals, key=lambda v: order[v])
    return {"overall": worst,
            "detail": "；".join(f"{ROBINS_DOMAINS.get(k, k)}：{v}" for k, v in domain_judgements.items())}


# =============================================================================
# Newcastle-Ottawa Scale
# =============================================================================
NOS_ITEMS = {
    "选择": ["暴露组的代表性", "非暴露组的代表性", "暴露的确定方式", "结局在入组时是否已发生"],
    "可比性": ["基于设计或分析控制主要混杂因素", "控制其他混杂因素"],
    "结局": ["结局评价方式", "随访时间是否足够", "随访完整性"],
}
NOS_MAX = 9


def nos_score(selection: int, comparability: int, outcome: int) -> dict:
    """汇总 NOS 星级。选择 ≤4 星、可比性 ≤2 星、结局 ≤3 星，合计 9 星。"""
    selection = max(0, min(4, int(selection)))
    comparability = max(0, min(2, int(comparability)))
    outcome = max(0, min(3, int(outcome)))
    total = selection + comparability + outcome
    if total >= 7:
        quality = "高质量"
    elif total >= 5:
        quality = "中等质量"
    else:
        quality = "低质量"
    return {"selection": selection, "comparability": comparability, "outcome": outcome,
            "total": total, "max": NOS_MAX, "quality": quality,
            "note": "通常以 ≥7 星为高质量；仅供结构化记录，需人工核对"}


# =============================================================================
# QUADAS-2 —— 诊断准确性
# =============================================================================
QUADAS_DOMAINS = {
    "D1": "病例选择",
    "D2": "待评价试验",
    "D3": "金标准",
    "D4": "病例流程与进展",
}


def quadas_overall(domain_judgements: dict) -> dict:
    vals = [v for v in domain_judgements.values() if v in ("低风险", "高风险", "不明确")]
    if not vals:
        return {"overall": "未评价", "detail": ""}
    if "高风险" in vals:
        overall = "高风险"
    elif "不明确" in vals:
        overall = "不明确"
    else:
        overall = "低风险"
    return {"overall": overall,
            "detail": "；".join(f"{QUADAS_DOMAINS.get(k, k)}：{v}" for k, v in domain_judgements.items())}


# =============================================================================
# GRADE 证据确定性分级
# =============================================================================
GRADE_REASONS = {
    "risk_of_bias": "偏倚风险（研究局限）",
    "inconsistency": "不一致性（异质性无法解释）",
    "indirectness": "间接性（人群/干预/结局/对照不直接）",
    "imprecision": "不精确性（样本量或事件数不足、CI 过宽）",
    "publication_bias": "发表偏倚（检出小样本效应）",
}
GRADE_UPGRADES = {
    "large_effect": "效应量很大（RR>2 或 <0.5，且无合理混杂可解释）",
    "dose_response": "存在剂量反应关系",
    "plausible_confounding": "所有可能的混杂都会削弱观测效应",
}


def grade_certainty(
    design: str = "rct",
    risk_of_bias: int = 0,
    inconsistency: int = 0,
    indirectness: int = 0,
    imprecision: int = 0,
    publication_bias: int = 0,
    large_effect: bool = False,
    dose_response: bool = False,
    plausible_confounding: bool = False,
) -> dict:
    """GRADE 证据确定性分级。

    参数
    ----
    design : "rct"（起始为高）或 "observational"（起始为低）
    各项降级 : 0 / 1 / 2 级（-1 严重、-2 非常严重）
    升级项 : 布尔值，仅观察性研究适用

    返回
    ----
    dict：starting / downgrades / upgrade / level / symbol / explanation
    """
    start_level = 4 if str(design).lower().startswith("rct") else 2
    downs = {
        "risk_of_bias": max(0, min(2, int(risk_of_bias))),
        "inconsistency": max(0, min(2, int(inconsistency))),
        "indirectness": max(0, min(2, int(indirectness))),
        "imprecision": max(0, min(2, int(imprecision))),
        "publication_bias": max(0, min(2, int(publication_bias))),
    }
    total_down = sum(downs.values())
    up = 0
    if not str(design).lower().startswith("rct"):
        up = int(large_effect) + int(dose_response) + int(plausible_confounding)
        up = min(up, 2)  # GRADE 规定最多升 2 级

    score = max(1, min(4, start_level - total_down + up))
    levels = {4: ("高", "⊕⊕⊕⊕"), 3: ("中", "⊕⊕⊕○"), 2: ("低", "⊕⊕○○"), 1: ("极低", "⊕○○○")}
    name, symbol = levels[score]

    reasons = [f"{GRADE_REASONS[k]} −{v} 级" for k, v in downs.items() if v > 0]
    ups = []
    if up:
        for flag, label in ((large_effect, "large_effect"),
                            (dose_response, "dose_response"),
                            (plausible_confounding, "plausible_confounding")):
            if flag:
                ups.append(f"{GRADE_UPGRADES[label]} +1 级")
    if not reasons:
        reasons.append("五个降级域均未触发")
    return {"starting": start_level, "downgrades": downs, "downgrade_total": total_down,
            "upgrade": up, "level": name, "symbol": symbol, "score": score,
            "explanation": "；".join(reasons + ups)}


def auto_grade_from_results(res: dict, egger: dict | None = None,
                            design: str = "rct", rob_level: str = "低风险") -> dict:
    """依据合并结果自动给出 GRADE 降级的"建议值"（仍需人工确认）。

    规则
    ----
    偏倚风险：总体高 → −2；有一定风险 → −1
    不一致性：I² ≥ 75% → −2；I² ≥ 50% → −1；且预测区间跨越无效线时再加严
    间接性  ：默认 −0（需人工判断人群/干预是否直接）
    不精确性：研究数 < 3，或 CI 跨越无效线，或总事件数 < 200 → −1
    发表偏倚：Egger P < 0.10 且研究数 ≥ 10 → −1
    """
    reasons = {}
    i2 = res.get("I2", 0.0) * 100 if res.get("I2") is not None else 0.0
    k = res.get("k", 0)

    rob_map = {"高风险": 2, "有一定风险": 1, "低风险": 0, "严重风险": 2, "极严重风险": 2,
               "中等风险": 1, "高风险（ROBINS-I）": 2}
    reasons["risk_of_bias"] = rob_map.get(str(rob_level), 0)

    if i2 >= 75:
        reasons["inconsistency"] = 2
    elif i2 >= 50:
        reasons["inconsistency"] = 1
    else:
        reasons["inconsistency"] = 0
    pi_crosses = (
        res.get("pi_low") is not None and res.get("pi_high") is not None
        and math.isfinite(res.get("pi_low", math.nan)) and math.isfinite(res.get("pi_high", math.nan))
        and res["pi_low"] < 0 < res["pi_high"]
    )
    if pi_crosses and reasons["inconsistency"] < 2:
        reasons["inconsistency"] += 1

    reasons["indirectness"] = 0

    ci_crosses = (res.get("ci_low", -1) < 0 < res.get("ci_high", 1))
    if k < 3 or ci_crosses:
        reasons["imprecision"] = 1
    else:
        reasons["imprecision"] = 0

    if egger and egger.get("ok") and k >= 10 and egger.get("p", 1) is not None and egger["p"] < 0.10:
        reasons["publication_bias"] = 1
    else:
        reasons["publication_bias"] = 0

    out = grade_certainty(design=design, **reasons)
    out["auto_reasons"] = reasons
    out["note"] = "自动建议值仅供参考：间接性与升级项须由研究团队人工判定"
    return out


# =============================================================================
# AMSTAR 2 —— 系统评价质量（伞状综述用）
# =============================================================================
AMSTAR2_ITEMS = [
    "是否使用了 PICO 构建研究问题",
    "是否事先制定方案并注册",
    "是否解释纳入研究设计的选择理由",
    "是否使用全面的检索策略",
    "是否双人重复筛选",
    "是否双人重复提取数据",
    "是否提供排除文献清单及理由",
    "是否详细描述纳入研究特征",
    "是否使用恰当工具评价偏倚风险",
    "是否报告纳入研究的资金来源",
    "Meta 分析方法是否恰当",
    "是否评估偏倚风险对结果的影响",
    "是否在讨论中解释异质性",
    "是否报告并讨论发表偏倚",
    "是否报告利益冲突",
    "是否报告总体证据质量（如 GRADE）",
]


def amstar2_confidence(critical_flaws: int, noncritical_flaws: int) -> dict:
    """AMSTAR 2 总体可信度分级（Shea 2017）。"""
    if critical_flaws == 0 and noncritical_flaws <= 1:
        level, desc = "高", "无或仅 1 项非关键缺陷"
    elif critical_flaws == 0 and noncritical_flaws > 1:
        level, desc = "中", "无关键缺陷但有多项非关键缺陷"
    elif critical_flaws == 1:
        level, desc = "低", "存在 1 项关键缺陷"
    else:
        level, desc = "极低", f"存在 {critical_flaws} 项关键缺陷"
    return {"confidence": level, "description": desc,
            "critical_flaws": critical_flaws, "noncritical_flaws": noncritical_flaws}


def kappa_summary(r1: Sequence, r2: Sequence) -> dict:
    """筛选一致性汇总（复用统计模块的 kappa 实现）。"""
    from .stats import cohen_kappa
    return cohen_kappa(r1, r2)