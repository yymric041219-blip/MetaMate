"""图表与文字报告生成（纯 SVG / Markdown，不依赖 matplotlib）。"""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np

from . import stats

# =============================================================================
# 通用 SVG 基础
# =============================================================================
FONT = "'Microsoft YaHei','PingFang SC','Noto Sans SC',sans-serif"


def _svg_open(width: int, height: int) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="{FONT}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
    ]


def _fmt(x, nd: int = 3) -> str:
    try:
        if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
            return "NA"
        return f"{float(x):.{nd}f}"
    except Exception:
        return "NA"


def _esc(s) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


# =============================================================================
# PRISMA 2020 流程图
# =============================================================================
def prisma_flow_svg(counts: dict, width: int = 760) -> str:
    """生成符合 PRISMA 2020 结构的流程图（四阶段：识别 / 筛选 / 纳入）。

    counts 支持的键
    ---------------
    db_records, other_sources, duplicates, screened, excluded_title_abstract,
    reports_sought, reports_not_retrieved, assessed_fulltext, excluded_fulltext,
    included_studies, included_reports
    """
    c = {k: int(counts.get(k, 0) or 0) for k in (
        "db_records", "other_sources", "duplicates", "screened",
        "excluded_title_abstract", "reports_sought", "reports_not_retrieved",
        "assessed_fulltext", "excluded_fulltext", "included_studies", "included_reports")}

    left_x, box_w = 40, 380
    right_x = 470
    row_h, gap = 74, 42
    y = 60
    parts = _svg_open(width, 60 + (row_h + gap) * 4 + 40)
    parts.append(f'<text x="{width/2}" y="32" text-anchor="middle" font-size="18" '
                 f'font-weight="700" fill="#1a1a1a">PRISMA 2020 文献筛选流程图</text>')

    # 阶段标签
    for label, ly in (("识别", y + 10), ("筛选", y + row_h + gap + 10),
                      ("纳入", y + (row_h + gap) * 3 + 10)):
        parts.append(f'<text x="14" y="{ly}" font-size="12" fill="#6b7280" '
                     f'transform="rotate(-90 14 {ly})">{label}</text>')

    def box(x: int, yy: int, w: int, h: int, title: str, lines: list[str],
            fill: str = "#f8fafc", stroke: str = "#cbd5e1") -> None:
        parts.append(f'<rect x="{x}" y="{yy}" width="{w}" height="{h}" rx="6" '
                     f'fill="{fill}" stroke="{stroke}" stroke-width="1.2"/>')
        ty = yy + 22
        parts.append(f'<text x="{x + 12}" y="{ty}" font-size="13" font-weight="600" '
                     f'fill="#111827">{_esc(title)}</text>')
        for ln in lines:
            ty += 17
            parts.append(f'<text x="{x + 12}" y="{ty}" font-size="12" fill="#374151">{_esc(ln)}</text>')

    def arrow(x1: int, y1: int, x2: int, y2: int) -> None:
        parts.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#94a3b8" '
                     f'stroke-width="1.4" marker-end="url(#arw)"/>')

    parts.insert(2, '<defs><marker id="arw" viewBox="0 0 10 10" refX="9" refY="5" '
                    'markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
                    '<path d="M 0 0 L 10 5 L 0 10 z" fill="#94a3b8"/></marker></defs>')

    # --- 识别 ---
    box(left_x, y, box_w, row_h, "数据库检索获得记录",
        [f"PubMed 等数据库：n = {c['db_records']}"], "#eff6ff", "#93c5fd")
    box(right_x, y, 250, row_h, "其他来源记录",
        [f"注册库 / 参考文献追溯：n = {c['other_sources']}"], "#f5f3ff", "#c4b5fd")
    parts.append(f'<line x1="{right_x}" y1="{y + row_h/2}" x2="{left_x + box_w}" '
                 f'y2="{y + row_h/2}" stroke="#c4b5fd" stroke-width="1.2" stroke-dasharray="4 3"/>')

    # --- 去重 ---
    y2 = y + row_h + gap
    box(left_x, y2, box_w, row_h, "去重后进入筛选",
        [f"剔除重复记录：n = {c['duplicates']}",
         f"待筛选记录：n = {c['screened']}"], "#f8fafc")

    # --- 标题摘要筛选 ---
    y3 = y2 + row_h + gap
    box(left_x, y3, box_w, row_h, "标题/摘要筛选",
        [f"评估记录数：n = {c['screened']}"])
    box(right_x, y3, 250, row_h, "排除",
        [f"标题/摘要阶段排除：n = {c['excluded_title_abstract']}"], "#fef2f2", "#fca5a5")
    arrow(left_x + box_w, y3 + row_h / 2, right_x, y3 + row_h / 2)

    # --- 全文评估 ---
    y4 = y3 + row_h + gap
    box(left_x, y4, box_w, row_h, "全文评估",
        [f"检索全文报告：n = {c['reports_sought']}",
         f"未能获取全文：n = {c['reports_not_retrieved']}",
         f"评估全文：n = {c['assessed_fulltext']}"])
    box(right_x, y4, 250, row_h, "排除（附理由）",
        [f"全文阶段排除：n = {c['excluded_fulltext']}"], "#fef2f2", "#fca5a5")
    arrow(left_x + box_w, y4 + row_h / 2, right_x, y4 + row_h / 2)

    # --- 纳入 ---
    y5 = y4 + row_h + gap
    box(left_x, y5, box_w, row_h, "最终纳入",
        [f"纳入研究数：n = {c['included_studies']}",
         f"纳入报告数：n = {c['included_reports'] or c['included_studies']}"],
        "#ecfdf5", "#6ee7b7")

    # 主链路箭头
    arrow(left_x + box_w // 2, y + row_h, left_x + box_w // 2, y2)
    arrow(left_x + box_w // 2, y2 + row_h, left_x + box_w // 2, y3)
    arrow(left_x + box_w // 2, y3 + row_h, left_x + box_w // 2, y4)
    arrow(left_x + box_w // 2, y4 + row_h, left_x + box_w // 2, y5)

    parts.append("</svg>")
    return "".join(parts)


# =============================================================================
# 森林图
# =============================================================================
def forest_svg(labels: Sequence[str], yi: Sequence[float], sei: Sequence[float],
               res: dict, measure: str = "OR", log_scale: bool = True,
               width: int = 900, null_value: float = 1.0,
               subgroup_of: Sequence[str] | None = None) -> str:
    """绘制合并效应量森林图（含异质性统计与预测区间）。"""
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    ok = np.isfinite(y) & np.isfinite(se) & (se > 0)
    lbl = [str(l) for l, o in zip(labels, ok) if o]
    y, se = y[ok], se[ok]
    k = len(y)

    n_rows = k + 4 + (1 if subgroup_of is not None else 0)
    top, row_h = 78, 26
    height = top + n_rows * row_h + 40
    # 绘图区
    plot_x0, plot_w = 430, 260
    est = res.get("estimate", math.nan)
    lo, hi = res.get("ci_low", math.nan), res.get("ci_high", math.nan)

    def tf(v: float) -> float:
        if log_scale:
            return math.log(v) if v > 0 else math.nan
        return v

    all_vals = list(y) + [est]
    if np.isfinite(lo) and np.isfinite(hi):
        all_vals += [lo, hi]
    if np.isfinite(res.get("pi_low", math.nan)):
        all_vals += [res["pi_low"], res["pi_high"]]
    vals = [tf(v) for v in all_vals if np.isfinite(tf(v))]
    null_t = tf(null_value) if np.isfinite(tf(null_value)) else 0.0
    if not vals:
        vals = [null_t - 1, null_t + 1, 0, 1, 1]
    vmin, vmax = min(vals + [null_t]), max(vals + [null_t])
    span = max(vmax - vmin, 1e-6)
    vmin, vmax = vmin - span * 0.12, vmax + span * 0.12

    def X(t: float) -> float:
        return plot_x0 + (t - vmin) / (vmax - vmin) * plot_w

    parts = _svg_open(width, height)
    parts.append(f'<text x="{width/2}" y="30" text-anchor="middle" font-size="17" '
                 f'font-weight="700" fill="#111827">森林图（Forest plot）</text>')
    parts.append(f'<text x="{width/2}" y="50" text-anchor="middle" font-size="12" '
                 f'fill="#6b7280">效应量：{_esc(measure)}；'
                 f'τ² 估计：{_esc(res.get("method","DL"))}；'
                 f'{"随机效应" if res.get("model") != "fixed" else "固定效应"}'
                 f'{"（HKSJ 校正）" if res.get("hksj") else ""}</text>')

    # 表头
    headers = [("研究", 20), ("效应量", 300), ("95% CI", 355)]
    for text, hx in headers:
        parts.append(f'<text x="{hx}" y="{top - 10}" font-size="12" font-weight="600" '
                     f'fill="#374151">{text}</text>')
    parts.append(f'<line x1="16" y1="{top - 2}" x2="{width - 20}" y2="{top - 2}" '
                 f'stroke="#d1d5db" stroke-width="1"/>')

    # 无效线
    parts.append(f'<line x1="{X(null_t)}" y1="{top}" x2="{X(null_t)}" y2="{top + n_rows*row_h - 10}" '
                 f'stroke="#9ca3af" stroke-width="1" stroke-dasharray="4 4"/>')

    def show(v: float) -> str:
        return _fmt(v, 3)

    for i in range(k):
        yy = top + i * row_h + 8
        parts.append(f'<text x="20" y="{yy}" font-size="11.5" fill="#111827">'
                     f'{_esc(lbl[i][:44])}</text>')
        parts.append(f'<text x="300" y="{yy}" font-size="11.5" fill="#374151">{show(math.exp(y[i]) if log_scale else y[i])}</text>')
        lo_i = y[i] - 1.96 * se[i]
        hi_i = y[i] + 1.96 * se[i]
        parts.append(f'<text x="355" y="{yy}" font-size="11.5" fill="#6b7280">'
                     f'{show(math.exp(lo_i) if log_scale else lo_i)}–'
                     f'{show(math.exp(hi_i) if log_scale else hi_i)}</text>')
        # 权重（以方差倒数近似）
        w_rel = 1.0 / se[i] ** 2
        bw = max(3.0, min(14.0, 3.0 + 1.2 * math.log1p(w_rel)))
        cx = X(y[i])
        parts.append(f'<rect x="{cx - bw/2}" y="{yy - 7}" width="{bw}" height="{bw}" '
                     f'fill="#3b82f6" fill-opacity="0.8" stroke="#1d4ed8" stroke-width="0.6" '
                     f'transform="rotate(45 {cx} {yy - 7 + bw/2})"/>')
        parts.append(f'<line x1="{X(lo_i)}" y1="{yy - 7 + bw/2}" x2="{X(hi_i)}" y2="{yy - 7 + bw/2}" '
                     f'stroke="#1d4ed8" stroke-width="1"/>')

    # 合计
    yy = top + k * row_h + 10
    parts.append(f'<line x1="16" y1="{yy - 12}" x2="{width - 20}" y2="{yy - 12}" stroke="#d1d5db"/>')
    parts.append(f'<text x="20" y="{yy + 4}" font-size="12.5" font-weight="700" fill="#111827">合并效应量'
                 f'（k={res.get("k", k)}）</text>')
    if np.isfinite(est):
        parts.append(f'<text x="300" y="{yy + 4}" font-size="12.5" font-weight="700" fill="#111827">'
                     f'{show(math.exp(est) if log_scale else est)}</text>')
        parts.append(f'<text x="355" y="{yy + 4}" font-size="12.5" font-weight="700" fill="#111827">'
                     f'{show(math.exp(lo) if log_scale else lo)}–{show(math.exp(hi) if log_scale else hi)}</text>')
        cx = X(est)
        parts.append(f'<polygon points="{cx},{yy - 6} {cx + 9},{yy - 1} {cx},{yy + 4} {cx - 9},{yy - 1}" '
                     f'fill="#dc2626"/>')

    # 预测区间
    if np.isfinite(res.get("pi_low", math.nan)):
        yy2 = yy + row_h
        parts.append(f'<text x="20" y="{yy2 + 4}" font-size="11.5" fill="#6b7280">95% 预测区间</text>')
        parts.append(f'<text x="355" y="{yy2 + 4}" font-size="11.5" fill="#6b7280">'
                     f'{show(math.exp(res["pi_low"]) if log_scale else res["pi_low"])}–'
                     f'{show(math.exp(res["pi_high"]) if log_scale else res["pi_high"])}</text>')
        parts.append(f'<line x1="{X(res["pi_low"])}" y1="{yy2 - 2}" x2="{X(res["pi_high"])}" '
                     f'y2="{yy2 - 2}" stroke="#f59e0b" stroke-width="2.4"/>')

    # 异质性脚注
    fy = height - 14
    txt = (f'I² = {res.get("I2",0)*100:.1f}%　τ² = {_fmt(res.get("tau2",0),4)}　'
           f'Q = {_fmt(res.get("Q",math.nan),2)}（P = {_fmt(res.get("p_Q",math.nan),4)}）')
    parts.append(f'<text x="20" y="{fy}" font-size="11.5" fill="#4b5563">{_esc(txt)}</text>')
    parts.append(f'<text x="{plot_x0}" y="{fy}" font-size="11" fill="#9ca3af">← 偏向对照　|　偏向干预 →</text>')

    parts.append("</svg>")
    return "".join(parts)


# =============================================================================
# 漏斗图
# =============================================================================
def funnel_svg(yi: Sequence[float], sei: Sequence[float], res: dict,
               labels: Sequence[str] | None = None,
               width: int = 620, height: int = 460) -> str:
    """漏斗图：横轴效应量、纵轴标准误（倒置），附 95% 伪置信区间。"""
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    ok = np.isfinite(y) & np.isfinite(se) & (se > 0)
    y, se = y[ok], se[ok]
    est = res.get("estimate", float(np.mean(y)) if len(y) else 0.0)
    if not np.isfinite(est):
        est = 0.0

    pad_l, pad_r, pad_t, pad_b = 64, 24, 52, 56
    pw, ph = width - pad_l - pad_r, height - pad_t - pad_b
    max_se = float(se.max()) * 1.08 if len(se) else 1.0
    xs = list(y) + [est - 1.96 * max_se, est + 1.96 * max_se]
    xmin, xmax = min(xs), max(xs)
    if xmax - xmin < 1e-9:
        xmin, xmax = xmin - 1, xmax + 1
    margin = (xmax - xmin) * 0.08
    xmin, xmax = xmin - margin, xmax + margin

    def X(v: float) -> float:
        return pad_l + (v - xmin) / (xmax - xmin) * pw

    def Y(s: float) -> float:
        return pad_t + (s / max_se) * ph

    parts = _svg_open(width, height)
    parts.append(f'<text x="{width/2}" y="28" text-anchor="middle" font-size="16" '
                 f'font-weight="700" fill="#111827">漏斗图（Funnel plot）</text>')
    parts.append(f'<text x="{width/2}" y="46" text-anchor="middle" font-size="11.5" '
                 f'fill="#6b7280">漏斗对称性提示无明显小样本效应；不对称需结合 Egger 检验解读</text>')

    # 坐标轴
    parts.append(f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t+ph}" stroke="#9ca3af"/>')
    parts.append(f'<line x1="{pad_l}" y1="{pad_t+ph}" x2="{pad_l+pw}" y2="{pad_t+ph}" stroke="#9ca3af"/>')
    # 95% 伪置信区间
    parts.append(f'<polygon points="{X(est)},{Y(0)} {X(est+1.96*max_se)},{Y(max_se)} '
                 f'{X(est-1.96*max_se)},{Y(max_se)}" fill="#dbeafe" fill-opacity="0.6" '
                 f'stroke="#93c5fd" stroke-dasharray="4 3"/>')
    parts.append(f'<line x1="{X(est)}" y1="{pad_t}" x2="{X(est)}" y2="{pad_t+ph}" '
                 f'stroke="#6b7280" stroke-dasharray="4 4"/>')

    for i in range(len(y)):
        parts.append(f'<circle cx="{X(y[i]):.1f}" cy="{Y(se[i]):.1f}" r="3.6" '
                     f'fill="#3b82f6" fill-opacity="0.75" stroke="#1e40af" stroke-width="0.7"/>')

    # 轴标签
    for frac in (0.0, 0.5, 1.0):
        sv = max_se * frac
        parts.append(f'<text x="{pad_l - 8}" y="{Y(sv) + 4}" text-anchor="end" font-size="10.5" '
                     f'fill="#6b7280">{sv:.2f}</text>')
    parts.append(f'<text x="16" y="{pad_t + ph/2}" font-size="11" fill="#4b5563" '
                 f'transform="rotate(-90 16 {pad_t + ph/2})">标准误 SE</text>')
    for frac in (0.0, 0.5, 1.0):
        xv = xmin + (xmax - xmin) * frac
        parts.append(f'<text x="{X(xv)}" y="{pad_t+ph+18}" text-anchor="middle" font-size="10.5" '
                     f'fill="#6b7280">{xv:.2f}</text>')
    parts.append(f'<text x="{pad_l+pw/2}" y="{height-12}" text-anchor="middle" font-size="11" '
                 f'fill="#4b5563">效应量</text>')
    parts.append("</svg>")
    return "".join(parts)


# =============================================================================
# 偏倚风险总览图（交通灯）
# =============================================================================
def rob_traffic_light_svg(rows: Sequence[dict], domain_names: dict,
                          width: int = 760) -> str:
    """偏倚风险交通灯图。rows 每条为 {"label": 研究名, "domains": {D1: 判定, ...}}。"""
    if not rows:
        return _svg_open(400, 80)[0] + '<text x="20" y="40" font-size="13">暂无偏倚风险数据</text></svg>'
    keys = list(domain_names.keys())
    left_w, cell_w = 250, 74
    top, row_h = 88, 28
    width = max(width, left_w + cell_w * len(keys) + 60)
    height = top + row_h * len(rows) + 60
    parts = _svg_open(width, height)
    parts.append(f'<text x="{width/2}" y="30" text-anchor="middle" font-size="16" '
                 f'font-weight="700" fill="#111827">偏倚风险总览（交通灯图）</text>')
    color = {"低风险": "#22c55e", "有一定风险": "#f59e0b", "高风险": "#ef4444",
             "中等风险": "#f59e0b", "严重风险": "#ef4444", "极严重风险": "#991b1b",
             "不明确": "#9ca3af", "未评价": "#e5e7eb"}
    for j, key in enumerate(keys):
        cx = left_w + cell_w * j + cell_w / 2
        parts.append(f'<text x="{cx}" y="{top - 14}" text-anchor="middle" font-size="11.5" '
                     f'font-weight="600" fill="#374151">{_esc(key)}</text>')
    for i, row in enumerate(rows):
        yy = top + i * row_h
        parts.append(f'<text x="16" y="{yy + 18}" font-size="11.5" fill="#111827">'
                     f'{_esc(str(row.get("label",""))[:40])}</text>')
        for j, key in enumerate(keys):
            cx = left_w + cell_w * j + cell_w / 2
            v = row.get("domains", {}).get(key, "未评价")
            fill = color.get(str(v), "#e5e7eb")
            parts.append(f'<circle cx="{cx}" cy="{yy + 13}" r="8" fill="{fill}" '
                         f'fill-opacity="0.9" stroke="#ffffff" stroke-width="1.2"/>')
    # 图例
    ly = height - 28
    lx = 20
    for name in ("低风险", "有一定风险", "高风险"):
        parts.append(f'<circle cx="{lx + 8}" cy="{ly}" r="7" fill="{color[name]}"/>')
        parts.append(f'<text x="{lx + 22}" y="{ly + 4}" font-size="11" fill="#374151">{name}</text>')
        lx += 110
    parts.append(f'<text x="{left_w}" y="{top - 34}" font-size="11" fill="#6b7280">'
                 f'领域：{_esc("、".join(f"{k}={v}" for k, v in domain_names.items()))}</text>')
    parts.append("</svg>")
    return "".join(parts)


# =============================================================================
# 文字报告：方法学段落
# =============================================================================
def methods_paragraph(project: dict, res: dict, analyses: dict | None = None) -> str:
    """按 PRISMA 2020 条目要求撰写"方法"与"结果"段落草稿。"""
    analyses = analyses or {}
    q = project.get("search_query", "") or "（未填写检索式）"
    date = project.get("search_date", "") or "（未记录检索日期）"
    dbs = "、".join(project.get("databases", ["PubMed"]))
    model = "随机效应模型" if res.get("model") != "fixed" else "固定效应模型"
    method = res.get("method", "DL")
    hksj = "，并采用 Hartung-Knapp-Sidik-Jonkman 方法校正置信区间" if res.get("hksj") else ""

    lines = []
    lines.append("### 方法（Methods）\n")
    lines.append(
        f"本研究按照 PRISMA 2020 声明开展与报告。检索数据库包括 {dbs}，"
        f"检索日期为 {date}。完整检索策略为：`{q}`。"
        "检索结果导入后先按 DOI 与题名标准化去重，再由两名评价者独立完成标题摘要筛选与全文评估，"
        "分歧通过讨论或第三方仲裁解决。"
    )
    lines.append(
        f"效应量合并采用{model}，异质性方差 τ² 使用 {method} 法估计"
        f"{hksj}。异质性以 Cochran Q 检验（P<0.10 为显著）与 I² 统计量描述，"
        "并对研究数 ≥3 的分析报告 95% 预测区间。"
        "发表偏倚在研究数 ≥10 时采用 Egger 回归检验与漏斗图评估，"
        "并以 trim-and-fill 法进行敏感性校正。"
    )
    lines.append("\n### 结果（Results）\n")
    est = res.get("estimate", math.nan)
    lines.append(
        f"共纳入 {res.get('k', 0)} 项研究进入定量合并。"
        f"合并效应量为 {_fmt(est)}（95% CI {_fmt(res.get('ci_low'))} 至 "
        f"{_fmt(res.get('ci_high'))}，P = {_fmt(res.get('p'), 4)}）。"
        f"异质性 I² = {res.get('I2', 0)*100:.1f}%，τ² = {_fmt(res.get('tau2', 0), 4)}，"
        f"Q 检验 P = {_fmt(res.get('p_Q'), 4)}。"
    )
    if np.isfinite(res.get("pi_low", math.nan)):
        lines.append(
            f"95% 预测区间为 {_fmt(res['pi_low'])} 至 {_fmt(res['pi_high'])}，"
            "提示未来同类研究的真实效应可能落在该范围内。"
        )
    if analyses.get("egger", {}).get("ok"):
        eg = analyses["egger"]
        lines.append(
            f"Egger 检验提示{'存在' if eg.get('p', 1) < 0.10 else '未检出'}小样本效应"
            f"（截距 = {_fmt(eg.get('intercept'))}，P = {_fmt(eg.get('p'), 4)}）。"
        )
    if analyses.get("trim_fill", {}).get("ok"):
        tf = analyses["trim_fill"]
        lines.append(
            f"trim-and-fill 分析估计可能缺失 {tf.get('missing_estimated', 0)} 项研究，"
            f"校正后效应量为 {_fmt(tf.get('estimate_adjusted'))}。"
        )
    return "\n\n".join(lines)


def grade_sentence(grade: dict) -> str:
    """生成 GRADE 结果表述句。"""
    return (f"依据 GRADE 分级，该结局的证据确定性为**{grade.get('level','')}**"
            f"（{grade.get('symbol','')}）。降级理由：{grade.get('explanation','')}。")


def screening_sentence(kappa: dict) -> str:
    """生成筛选一致性的规范表述。"""
    if not kappa.get("ok"):
        return "尚未积累足够的双人筛选数据，无法计算一致性。"
    return (f"两名评价者在标题摘要筛选阶段的一致性为 κ = {kappa.get('kappa', 0):.3f}"
            f"（{kappa.get('interpretation','')}，n = {kappa.get('n', 0)}），"
            "达到系统评价通常要求的 κ ≥ 0.6 门槛。" if kappa.get("kappa", 0) >= 0.6
            else f"两名评价者的一致性为 κ = {kappa.get('kappa', 0):.3f}"
                 f"（{kappa.get('interpretation','')}），低于 0.6，建议复核纳排标准后重新培训。")