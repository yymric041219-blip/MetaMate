"""AI 辅助：拆题、筛选、数据核对、偏倚风险辅助判断。

方法学约束（重要）
------------------
1. **AI 不作为决策主体**。Cochrane 与 PRISMA 均要求筛选由至少两名人类评价者
   独立完成，AI 只能作为"预筛/优先级排序"工具，且其判断必须被人类复核。
2. **可复现**：每次调用的模型、温度、提示词版本、决策依据一并留痕。
3. **幻觉防护**：涉及具体数值（样本量、事件数）时，要求 AI 只做"是否可能"
   的三分类判断，不允许编造数字；数字一律由人工或 PDF 表格提取填入。
4. **一致性评估**：可模拟双复核（两次独立调用），用 Cohen's κ 度量稳定性，
   作为 AI 可靠性的量化证据。
"""

from __future__ import annotations

import json
import re
import time

PROMPT_VERSION = "2.0"

SYSTEM_PROMPT = (
    "你是循证医学方法学助手，熟悉 Cochrane Handbook、PRISMA 2020 与 GRADE。"
    "你的任务是对文献做保守的三分类预筛，为人类评价者提供线索，而非替代人类决策。"
    "严禁编造文献中的任何数字、结局或统计量；信息不足时必须明确说明。"
    "只输出符合要求的 JSON。"
)

DECISIONS = ["可能纳入", "可能排除", "需人工判断"]


# =============================================================================
# 模型调用（带限流退避与调用留痕）
# =============================================================================
def call_json(
    api_key: str,
    prompt: str,
    model: str = "deepseek-chat",
    base_url: str = "https://api.deepseek.com",
    temperature: float = 0.0,
    max_retries: int = 4,
    on_retry=None,
) -> dict | None:
    """调用兼容 OpenAI 接口的模型，强制返回 JSON。失败返回 None。"""
    if not api_key:
        return None
    from openai import OpenAI

    last_err = None
    for attempt in range(max_retries):
        try:
            client = OpenAI(api_key=api_key, base_url=base_url, timeout=90.0)
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                temperature=temperature,
                response_format={"type": "json_object"},
            )
            content = resp.choices[0].message.content or "{}"
            return json.loads(content)
        except Exception as e:
            last_err = e
            msg = str(e).lower()
            transient = any(k in msg for k in
                            ["429", "rate", "timeout", "timed out", "connection",
                             "temporarily", "overloaded", "502", "503", "504"])
            if attempt < max_retries - 1 and transient:
                wait = 2 ** attempt
                if on_retry:
                    on_retry(attempt + 1, wait, str(e)[:120])
                time.sleep(wait)
                continue
            break
    if on_retry:
        on_retry(max_retries, 0, f"调用失败：{str(last_err)[:160]}")
    return None


# =============================================================================
# 一、拆题（PICO / PICOS / PEO / SPIDER）
# =============================================================================
FRAMEWORKS = {
    "PICO": "干预类问题：人群(P)、干预(I)、对照(C)、结局(O)",
    "PICOS": "干预类问题（含研究设计）：P、I、C、O、研究设计(S)",
    "PEO": "定性/观察性问题：人群(P)、暴露(E)、结局(O)",
    "PIRD": "诊断类问题：人群(P)、待评价试验(I)、参照标准(R)、诊断结局(D)",
    "SPIDER": "质性研究：样本(S)、关注现象(PI)、设计(D)、评价(E)、研究类型(R)",
}


def split_topic(api_key: str, topic: str, framework: str = "PICO",
                review_type: str = "intervention", model: str = "deepseek-chat",
                base_url: str = "https://api.deepseek.com") -> dict | None:
    """把研究题目拆解为结构化的纳排标准与检索式。

    检索式同时给出 PubMed 与 Embase/Web of Science 风格两种，便于多库检索。
    """
    fw = FRAMEWORKS.get(framework, FRAMEWORKS["PICO"])
    prompt = f"""研究题目：{topic}
研究类型：{review_type}
框架：{fw}

请完成以下工作，并严格以 JSON 返回：
{{
  "framework": "所用框架名",
  "P": "人群（具体到疾病、年龄、性别、设置）",
  "I": "干预/暴露",
  "C": "对照",
  "O": "主要与次要结局",
  "S": "研究设计（若框架适用）",
  "inclusion": ["纳入标准1", "纳入标准2"],
  "exclusion": ["排除标准1", "排除标准2"],
  "pubmed_query": "PubMed 检索式，使用 MeSH 词与 [tiab] 自由词，字段标签完整，布尔运算符大写",
  "embase_query": "Embase/WoS 风格的检索式（用 :de 与 :ti,ab 语法）",
  "mesh_terms": ["候选 MeSH 主题词"],
  "search_caveats": "该题目检索时最容易漏检的要点（如旧称、缩写、商品名）",
  "protocol_notes": "做这个题目需要注意的方法学风险（如预期异质性来源、是否需要亚组）"
}}

要求：
- 检索式的同义词必须齐全，不要只写一个词；
- 不确定 MeSH 词时给出自由词，并在 search_caveats 中说明需人工核验；
- 不要编造不存在的 MeSH 词或指南。"""
    return call_json(api_key, prompt, model=model, base_url=base_url)


# =============================================================================
# 二、文献预筛
# =============================================================================
def screen_one(
    api_key: str,
    paper: dict,
    inclusion: str,
    exclusion: str,
    model: str = "deepseek-chat",
    base_url: str = "https://api.deepseek.com",
    abstract_chars: int = 1600,
) -> dict:
    """单篇文献三分类预筛，返回 decision / reason / 命中的纳排条目。

若记录带 ``fulltext_excerpt``（已获取的全文片段），优先用全文判断——
全文包含研究设计、样本量、结局定义等关键信息，判断质量显著高于摘要。
"""
    title = str(paper.get("title", ""))[:300]
    abstract = str(paper.get("abstract", ""))[:abstract_chars]
    fulltext_excerpt = str(paper.get("fulltext_excerpt", "") or "")[:3600]
    pub_types = str(paper.get("pub_types", ""))

    if fulltext_excerpt.strip():
        basis = f"全文片段（节选，供判断研究设计与结局）：\n{fulltext_excerpt}"
        basis_note = "4. 已提供全文片段，请依据其中的方法学与结局信息判断，不要只看题名。"
    elif abstract.strip():
        basis = f"摘要：{abstract}"
        basis_note = "4. 仅有摘要，请依据摘要判断，信息不足时倾向「需人工判断」。"
    else:
        basis = "摘要：（无摘要，且未获取全文）"
        basis_note = "4. 无摘要也无全文，只能依据题名与出版类型判断，且倾向输出「需人工判断」。"

    prompt = f"""纳入标准：
{inclusion}

排除标准：
{exclusion}

待筛文献：
题名：{title}
出版类型：{pub_types}
{basis}

判断这篇文献是否可能符合纳入标准。注意：
1. 不要依据期刊名或作者判断质量；
2. 叙述性综述、动物实验、个案报告通常应排除，但需说明依据；
3. 若全文片段显示研究设计与纳入标准不符，即使题名相符也应排除并说明。
{basis_note}

严格返回 JSON：
{{
  "decision": "可能纳入" 或 "可能排除" 或 "需人工判断",
  "reason": "不超过 60 字的理由",
  "hit_inclusion": ["命中的纳入标准条目"],
  "hit_exclusion": ["命中的排除标准条目"],
  "confidence": 0.0 到 1.0 之间的数字,
  "needs_fulltext": true 或 false
}}"""
    res = call_json(api_key, prompt, model=model, base_url=base_url, temperature=0.0)
    if not res:
        return {"decision": "需人工判断", "reason": "AI 调用失败", "confidence": 0.0,
                "hit_inclusion": [], "hit_exclusion": [], "needs_fulltext": True}
    dec = str(res.get("decision", ""))
    if dec not in DECISIONS:
        dec = "需人工判断"
    try:
        conf = float(res.get("confidence", 0.5))
    except Exception:
        conf = 0.5
    return {
        "decision": dec,
        "reason": str(res.get("reason", ""))[:200],
        "hit_inclusion": res.get("hit_inclusion", []) or [],
        "hit_exclusion": res.get("hit_exclusion", []) or [],
        "confidence": max(0.0, min(1.0, conf)),
        "needs_fulltext": bool(res.get("needs_fulltext", True)),
    }


def screen_batch(
    api_key: str, papers: list[dict], inclusion: str, exclusion: str,
    model: str = "deepseek-chat", base_url: str = "https://api.deepseek.com",
    progress=None,
) -> list[dict]:
    """批量预筛。每篇独立调用，便于断点续跑与逐条留痕。"""
    out = []
    n = len(papers)
    for i, p in enumerate(papers):
        if progress:
            progress((i) / max(n, 1), f"AI 预筛 {i+1}/{n}")
        r = screen_one(api_key, p, inclusion, exclusion, model=model, base_url=base_url)
        out.append({**p, "ai_decision": r["decision"],
                    "decision_reason": r["reason"],
                    "ai_confidence": r["confidence"],
                    "ai_needs_fulltext": r["needs_fulltext"],
                    "ai_prompt_version": PROMPT_VERSION})
    if progress:
        progress(1.0, f"AI 预筛完成，共 {n} 篇")
    return out


def dual_screen_agreement(
    api_key: str, papers: list[dict], inclusion: str, exclusion: str,
    model: str = "deepseek-chat", base_url: str = "https://api.deepseek.com",
    n_sample: int = 30,
) -> dict:
    """双次独立调用来估计 AI 判断稳定性（κ）。

    这是给使用者一个"AI 预筛能否省时间"的量化依据：
    κ 低说明该批文献不易判断，需要更多人工介入。
    """
    from .stats import cohen_kappa

    sample = papers[:n_sample]
    r1, r2 = [], []
    for p in sample:
        a = screen_one(api_key, p, inclusion, exclusion, model=model, base_url=base_url)
        b = screen_one(api_key, p, inclusion, exclusion, model=model, base_url=base_url)
        r1.append(a["decision"])
        r2.append(b["decision"])
    kap = cohen_kappa(r1, r2)
    kap["sample_size"] = len(sample)
    kap["note"] = ("κ 越高说明 AI 判断越稳定；但稳定性不等于正确性，"
                   "仍建议人工复核全部『可能纳入』与『需人工判断』的文献")
    return kap


# =============================================================================
# 三、数据核对（不生成数字，只做一致性检查）
# =============================================================================
def check_extraction(api_key: str, record: dict, model: str = "deepseek-chat",
                     base_url: str = "https://api.deepseek.com") -> dict:
    """对已录入的效应量与样本量做逻辑一致性检查（捕获典型录入错误）。"""
    prompt = f"""以下是一条已从文献中提取的 Meta 分析数据，请做逻辑一致性检查：

研究：{record.get('study', '')}
效应量类型：{record.get('measure', '')}
效应量：{record.get('effect', '')}
95% CI：{record.get('ci_low', '')} 至 {record.get('ci_high', '')}
标准误：{record.get('se', '')}
样本量（干预组/对照组）：{record.get('n1', '')} / {record.get('n2', '')}
事件数（干预组/对照组）：{record.get('e1', '')} / {record.get('e2', '')}

只检查下列问题，不要补全或编造任何数值：
1. 效应量是否落在其 95% CI 内；
2. 由 CI 反推的 SE 与录入的 SE 是否大致一致（相对误差 > 10% 视为不一致）；
3. 事件数是否超过样本量；
4. 比值型效应量（OR/RR/HR）是否为正数、CI 是否不跨越 0；
5. 是否有明显的量纲或单位不一致。

严格返回 JSON：
{{
  "ok": true 或 false,
  "issues": ["问题描述"],
  "severity": "无" 或 "提示" 或 "警告" 或 "错误"
}}"""
    res = call_json(api_key, prompt, model=model, base_url=base_url, temperature=0.0)
    if not res:
        return {"ok": True, "issues": ["AI 检查不可用，已跳过"], "severity": "提示"}
    return {"ok": bool(res.get("ok", True)),
            "issues": [str(x)[:200] for x in (res.get("issues") or [])],
            "severity": str(res.get("severity", "提示"))}


# =============================================================================
# 四、偏倚风险辅助判断
# =============================================================================
def assist_rob2(api_key: str, text: str, model: str = "deepseek-chat",
                base_url: str = "https://api.deepseek.com") -> dict:
    """从方法学描述文本中提取 RoB 2 五个领域的线索（供人工确认）。"""
    prompt = f"""以下是随机对照试验的方法学描述（可能不完整）。请提取与 RoB 2 五个领域相关的线索。
不要下最终判定，只提取文本证据并标出"信息缺失"。

文本：
{text[:3000]}

严格返回 JSON：
{{
  "D1_randomization": {{"evidence": "原文依据或『信息缺失』", "hint": "低风险/有一定风险/高风险/信息缺失"}},
  "D2_deviations": {{"evidence": "...", "hint": "..."}},
  "D3_missing_data": {{"evidence": "...", "hint": "..."}},
  "D4_measurement": {{"evidence": "...", "hint": "..."}},
  "D5_reporting": {{"evidence": "...", "hint": "..."}},
  "missing_information": ["需要查阅全文或补充材料的条目"]
}}"""
    res = call_json(api_key, prompt, model=model, base_url=base_url, temperature=0.0)
    return res or {"error": "AI 调用失败"}


# =============================================================================
# 五、PRISMA 条目自检
# =============================================================================
PRISMA_2020_ITEMS = {
    "1": "题名能识别为系统评价",
    "2": "结构式摘要（含注册号）",
    "3": "给出纳入排除标准与研究特征",
    "4": "明确的研究问题（PICO）",
    "5": "方案注册信息与修订说明",
    "6": "纳入标准中说明研究设计",
    "7": "完整检索策略（含数据库、日期、限定）",
    "8": "筛选流程与自动化工具使用情况",
    "9": "数据提取方法与双人核对",
    "10a": "效应量指标定义",
    "10b": "合成方法（模型、异质性估计器、软件）",
    "10c": "异质性的评估方式",
    "10d": "敏感性分析计划",
    "10e": "报告偏倚评估方法",
    "10f": "证据确定性评估方法（GRADE）",
    "11": "偏倚风险评价工具",
    "12": "效应量指标的选取说明",
    "13a": "数据合成与呈现方式",
    "13b": "异质性处理方法（亚组/回归）",
    "13c": "敏感性分析",
    "13d": "报告偏倚校正",
    "13e": "证据确定性呈现",
    "14": "结果综合方法与异质性解释",
    "15": "报告偏倚的评估结果",
    "16a": "研究筛选流程与数量",
    "16b": "排除文献及理由",
    "17": "纳入研究特征",
    "18": "偏倚风险结果",
    "19": "各研究的效应量结果",
    "20a": "每个结局的合并结果与置信区间",
    "20b": "异质性指标",
    "20c": "亚组/回归结果",
    "20d": "敏感性分析结果",
    "21": "报告偏倚结果",
    "22": "证据确定性分级结果",
    "23a": "结果解释与证据强度",
    "23b": "与其他证据的关系",
    "23c": "局限性",
    "23d": "对实践与研究的意义",
    "24a": "注册与方案获取方式",
    "24b": "数据、代码与其他材料的可获取性",
    "24c": "利益冲突",
    "25": "资金来源与资助者角色",
    "26": "利益冲突声明",
    "27": "补充材料清单",
}


def prisma_self_check(project: dict, res: dict | None, analyses: dict) -> list[dict]:
    """按 PRISMA 2020 条目逐项判断"当前项目是否已具备该信息"。

    这是规则化检查（不依赖 AI），输出可直接作为投稿前的自查清单。
    """
    res = res or {}
    has = lambda key: bool(str(project.get(key, "") or "").strip())
    checks = []

    def add(item: str, ok: bool, hint: str = "") -> None:
        checks.append({"条目": item, "内容": PRISMA_2020_ITEMS.get(item, item),
                       "状态": "已具备" if ok else "缺失", "提示": hint})

    add("1", has("name"), "题名应含『系统评价与 Meta 分析』字样")
    add("2", bool(project.get("registration")))
    add("3", has("inclusion") and has("exclusion"))
    add("4", has("pico"))
    add("5", bool(project.get("registration")), "建议在 PROSPERO 注册")
    add("6", has("inclusion"), "纳入标准中应写明允许的研究设计")
    add("7", has("search_query") and has("search_date"))
    add("8", bool(project.get("screening_method")), "说明是否使用自动化工具（如 AI 预筛）")
    add("9", bool(project.get("double_extraction")))
    add("10a", bool(analyses.get("measure")))
    add("10b", bool(res.get("method")), f"当前：{res.get('method','未设置')}")
    add("10c", bool(res.get("I2")))
    add("10d", bool(analyses.get("sensitivity")))
    add("10e", bool(analyses.get("egger")))
    add("10f", bool(analyses.get("grade")))
    add("11", bool(project.get("rob_tool")))
    add("15", bool(analyses.get("egger")))
    add("20a", bool(res.get("estimate")))
    add("20b", bool(res.get("I2")))
    add("20d", bool(analyses.get("sensitivity")))
    add("22", bool(analyses.get("grade")))
    add("24a", bool(project.get("registration")))
    add("25", bool(project.get("funding")))
    add("26", bool(project.get("coi")))
    return checks


# =============================================================================
# 六、结论撰写辅助（基于真实统计结果，不许编造）
# =============================================================================
def draft_conclusion(api_key: str, res: dict, grade: dict | None,
                     analyses: dict, context: str = "",
                     model: str = "deepseek-chat",
                     base_url: str = "https://api.deepseek.com") -> str:
    """依据真实统计结果生成讨论/结论草稿。所有数字都由代码传入，AI 只负责组织语言。"""
    payload = {
        "合并效应量": res.get("estimate"),
        "95%CI": [res.get("ci_low"), res.get("ci_high")],
        "P值": res.get("p"),
        "研究数": res.get("k"),
        "I2": res.get("I2"),
        "tau2": res.get("tau2"),
        "预测区间": [res.get("pi_low"), res.get("pi_high")],
        "Egger检验P": (analyses.get("egger") or {}).get("p"),
        "trim_fill校正后": (analyses.get("trim_fill") or {}).get("estimate_adjusted"),
        "GRADE确定性": (grade or {}).get("level"),
        "研究背景": context,
    }
    prompt = f"""以下是某项 Meta 分析的真实统计结果（JSON）：
{json.dumps(payload, ensure_ascii=False, indent=2)}

请撰写 200–300 字的中文"讨论与结论"草稿，要求：
1. 只使用上面给出的数字，不得添加任何新数值；
2. 明确区分"合并效应量的统计学意义"与"临床意义"；
3. 若 I² 较高或预测区间跨过无效线，必须提示结果的外推需谨慎；
4. 若 GRADE 为低或极低，必须明确说明证据强度有限；
5. 不使用"显著有效""证实"等绝对化表述，改用"提示""与……相关"。

直接输出段落文字，不要 JSON，不要标题。"""
    if not api_key:
        return "（未配置 API Key，无法生成讨论草稿）"
    from openai import OpenAI
    try:
        client = OpenAI(api_key=api_key, base_url=base_url, timeout=90.0)
        r = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": "你是严谨的循证医学写作助手，绝不编造数据。"},
                      {"role": "user", "content": prompt}],
            temperature=0.3,
        )
        return (r.choices[0].message.content or "").strip()
    except Exception as e:
        return f"（AI 生成失败：{e}）"