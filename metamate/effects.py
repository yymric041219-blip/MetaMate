"""效应量换算与转换。

覆盖 MetaMate 支持的多种分析形式：

* 二分类        OR / RR / RD（含零事件连续性校正）
* 连续型        MD / SMD（Hedges g，含小样本校正）
* 单臂 / 率     logit / Freeman-Tukey 双反正弦 / 原始比例
* 相关性        Fisher z
* 生存          由 HR + CI、或 log-rank P + 事件数反推 log HR
* 通用换算      由 CI / p 值 / 四格表反推 SE；效应量之间互换
* 诊断准确性    敏感度/特异度的 logit + 双变量随机效应模型

所有函数统一返回 (yi, sei, meta) 结构，meta 记录所用的转换口径，
便于在报告的方法学段落中如实交代。
"""

from __future__ import annotations

import math
from typing import Iterable, Sequence

import numpy as np

from . import stats

# =============================================================================
# 一、通用工具
# =============================================================================
Z975 = stats.norm_ppf(0.975)


def se_from_ci(ci_low: float, ci_high: float, log_scale: bool = False) -> float:
    """由 95% 置信区间反推标准误。

    log_scale=True 时先把区间取对数（用于 OR/RR/HR 等比值型效应量）。
    """
    lo, hi = float(ci_low), float(ci_high)
    if not (np.isfinite(lo) and np.isfinite(hi)) or lo >= hi:
        return math.nan
    if log_scale:
        if lo <= 0 or hi <= 0:
            return math.nan
        lo, hi = math.log(lo), math.log(hi)
    return (hi - lo) / (2 * Z975)


def se_from_p(estimate: float, p_value: float, two_sided: bool = True) -> float:
    """由效应量与 p 值反推标准误（正态近似）。"""
    if not (0 < p_value <= 1) or estimate == 0:
        return math.nan
    p = p_value / 2 if two_sided else p_value
    z = abs(stats.norm_ppf(1 - p))
    if z == 0:
        return math.nan
    return abs(estimate) / z


# =============================================================================
# 二、二分类数据
# =============================================================================
BINARY_MEASURES = {
    "OR": "比值比 Odds Ratio（log 尺度合并后回转换）",
    "RR": "相对危险度 Risk Ratio",
    "RD": "危险差 Risk Difference（原始尺度）",
    "AS": "Arcsine 差异（方差稳定，适合极端比例）",
}


def binary_2x2(
    a: Sequence[float], n1: Sequence[float], c: Sequence[float], n2: Sequence[float],
    measure: str = "OR", cc: float = 0.5, study_labels: Sequence[str] | None = None,
) -> dict:
    """由四格表计算二分类效应量。

    参数
    ----
    a, n1 : 处理组事件数、总数
    c, n2 : 对照组事件数、总数
    measure : OR / RR / RD / AS
    cc : 零事件时的连续性校正量（0.5 为 Cochrane 传统做法）

    返回
    ----
    dict(yi, sei, labels, measure, transformation, n_corrected, notes)
    """
    a = np.asarray(a, dtype=float)
    n1 = np.asarray(n1, dtype=float)
    c = np.asarray(c, dtype=float)
    n2 = np.asarray(n2, dtype=float)
    k = len(a)
    measure = measure.upper()
    if not (len(n1) == len(c) == len(n2) == k):
        raise ValueError("四格表各列长度必须一致")

    notes: list[str] = []
    n_corrected = 0
    yi = np.full(k, np.nan)
    sei = np.full(k, np.nan)

    for i in range(k):
        a_i, c_i, n1_i, n2_i = a[i], c[i], n1[i], n2[i]
        b_i, d_i = n1_i - a_i, n2_i - c_i
        if min(n1_i, n2_i) <= 0:
            notes.append(f"第 {i + 1} 项两组样本量为 0，已跳过")
            continue
        zero = (a_i == 0) or (c_i == 0) or (b_i == 0) or (d_i == 0)
        if zero and measure in ("OR", "RR"):
            a_i, b_i, c_i, d_i = a_i + cc, b_i + cc, c_i + cc, d_i + cc
            n1_i, n2_i = n1_i + 2 * cc, n2_i + 2 * cc
            n_corrected += 1

        if measure == "OR":
            if a_i <= 0 or b_i <= 0 or c_i <= 0 or d_i <= 0:
                continue
            yi[i] = math.log((a_i * d_i) / (b_i * c_i))
            sei[i] = math.sqrt(1 / a_i + 1 / b_i + 1 / c_i + 1 / d_i)
        elif measure == "RR":
            if a_i <= 0 or c_i <= 0:
                continue
            yi[i] = math.log((a_i / n1_i) / (c_i / n2_i))
            sei[i] = math.sqrt(1 / a_i - 1 / n1_i + 1 / c_i - 1 / n2_i)
        elif measure == "RD":
            p1, p2 = a[i] / n1_i, c[i] / n2_i
            yi[i] = p1 - p2
            sei[i] = math.sqrt(p1 * (1 - p1) / n1_i + p2 * (1 - p2) / n2_i)
        elif measure == "AS":
            # Freeman-Tukey 型反正弦差（对极端比例更稳健）
            p1, p2 = a[i] / n1_i, c[i] / n2_i
            yi[i] = math.asin(math.sqrt(p1)) - math.asin(math.sqrt(p2))
            sei[i] = math.sqrt(1 / (4 * n1_i) + 1 / (4 * n2_i))
        else:
            raise ValueError(f"未知的二分类效应量：{measure}")

    if n_corrected:
        notes.append(
            f"{n_corrected} 项研究存在零事件，已加 {cc} 连续性校正"
            "（建议改用 Mantel-Haenszel 或 Peto 法做敏感性分析）"
        )
    labels = list(study_labels) if study_labels is not None else [f"研究{i + 1}" for i in range(k)]

    return {
        "yi": yi, "sei": sei, "labels": labels, "measure": measure,
        "log_scale": measure in ("OR", "RR", "AS"),
        "transformation": BINARY_MEASURES.get(measure, measure),
        "n_corrected": n_corrected, "notes": notes,
    }


def back_transform(est: float, lo: float, hi: float, measure: str) -> tuple[float, float, float]:
    """把 log 尺度的合并结果回转换到原始尺度。"""
    measure = str(measure).upper()
    if measure in ("OR", "RR", "HR"):
        return math.exp(est), math.exp(lo), math.exp(hi)
    if measure == "AS":
        return math.sin(est) ** 2, math.sin(lo) ** 2, math.sin(hi) ** 2
    return est, lo, hi


# =============================================================================
# 三、连续型数据
# =============================================================================
def continuous(
    m1: Sequence[float], sd1: Sequence[float], n1: Sequence[float],
    m2: Sequence[float], sd2: Sequence[float], n2: Sequence[float],
    measure: str = "MD", study_labels: Sequence[str] | None = None,
) -> dict:
    """由两组均值/标准差/样本量计算连续型效应量。

    MD  : 均数差（原始单位，仅在测量工具相同时可合并）
    SMD : 标准化均数差（Hedges g，小样本校正）
    ROM : 反应比（log ratio of means）
    """
    m1 = np.asarray(m1, dtype=float)
    sd1 = np.asarray(sd1, dtype=float)
    n1 = np.asarray(n1, dtype=float)
    m2 = np.asarray(m2, dtype=float)
    sd2 = np.asarray(sd2, dtype=float)
    n2 = np.asarray(n2, dtype=float)
    k = len(m1)
    measure = str(measure).upper()
    yi = np.full(k, np.nan)
    sei = np.full(k, np.nan)
    notes: list[str] = []
    swapped = 0

    for i in range(k):
        if min(n1[i], n2[i]) < 2 or sd1[i] < 0 or sd2[i] < 0:
            notes.append(f"第 {i + 1} 项样本量或标准差无效，已跳过")
            continue
        if measure == "MD":
            yi[i] = m1[i] - m2[i]
            sei[i] = math.sqrt(sd1[i] ** 2 / n1[i] + sd2[i] ** 2 / n2[i])
        elif measure == "SMD":
            dof = n1[i] + n2[i] - 2
            sp = math.sqrt(((n1[i] - 1) * sd1[i] ** 2 + (n2[i] - 1) * sd2[i] ** 2) / dof) if dof > 0 else math.nan
            if not np.isfinite(sp) or sp <= 0:
                notes.append(f"第 {i + 1} 项合并标准差为 0，已跳过")
                continue
            d = (m1[i] - m2[i]) / sp
            j = 1 - 3 / (4 * dof - 1) if dof > 1 else 1.0  # Hedges 小样本校正
            g = d * j
            yi[i] = g
            # Hedges & Olkin 方差（含 g² 项）
            v = (n1[i] + n2[i]) / (n1[i] * n2[i]) + g**2 / (2 * (n1[i] + n2[i]))
            sei[i] = math.sqrt(v)
        elif measure == "ROM":
            if m1[i] <= 0 or m2[i] <= 0:
                notes.append(f"第 {i + 1} 项均值为非正数，不适用反应比，已跳过")
                continue
            yi[i] = math.log(m1[i] / m2[i])
            cv1 = sd1[i] / m1[i]
            cv2 = sd2[i] / m2[i]
            sei[i] = math.sqrt(cv1**2 / n1[i] + cv2**2 / n2[i])
        else:
            raise ValueError(f"未知的连续型效应量：{measure}")

    labels = list(study_labels) if study_labels is not None else [f"研究{i + 1}" for i in range(k)]
    if measure == "MD":
        notes.append("MD 仅在测量工具与单位一致时可合并；不一致请改用 SMD")
    return {
        "yi": yi, "sei": sei, "labels": labels, "measure": measure,
        "log_scale": measure == "ROM",
        "transformation": {"MD": "均数差 MD", "SMD": "标准化均数差（Hedges g）",
                           "ROM": "反应比 ROM（log 尺度）"}[measure],
        "notes": notes, "n_corrected": swapped,
    }


# =============================================================================
# 四、单组率 / 单臂研究
# =============================================================================
PROP_TRANSFORMS = {
    "logit": "logit 转换（常用，比例极接近 0 或 1 时方差不稳）",
    "FT": "Freeman-Tukey 双反正弦（比例极端时更稳健，需回转换）",
    "PRAW": "原始比例（不推荐直接合并，仅作对照）",
    "PAS": "反正弦平方根",
}


def single_proportion(
    events: Sequence[float], totals: Sequence[float],
    transform: str = "logit", study_labels: Sequence[str] | None = None,
    cc: float = 0.5,
) -> dict:
    """单组率 Meta 分析（患病率、发生率、单臂试验缓解率等）。"""
    e = np.asarray(events, dtype=float)
    n = np.asarray(totals, dtype=float)
    k = len(e)
    yi = np.full(k, np.nan)
    sei = np.full(k, np.nan)
    transform = str(transform).upper() if str(transform).upper() in ("FT", "PRAW", "PAS") else "logit"
    notes: list[str] = []
    corrected = 0

    for i in range(k):
        if n[i] <= 0:
            continue
        x, nn = e[i], n[i]
        p = x / nn
        if transform == "logit":
            if x == 0 or x == nn:
                x, nn = x + cc, nn + 2 * cc
                corrected += 1
            p = x / nn
            yi[i] = math.log(p / (1 - p))
            sei[i] = math.sqrt(1 / x + 1 / (nn - x))
        elif transform == "FT":
            yi[i] = math.asin(math.sqrt(x / (nn + 1))) + math.asin(math.sqrt((x + 1) / (nn + 1)))
            sei[i] = math.sqrt(1 / (nn + 0.5))
        elif transform == "PAS":
            yi[i] = math.asin(math.sqrt(p))
            sei[i] = math.sqrt(1 / (4 * nn))
        else:  # PRAW
            yi[i] = p
            sei[i] = math.sqrt(p * (1 - p) / nn) if 0 < p < 1 else math.sqrt(1e-8)

    if corrected:
        notes.append(f"{corrected} 项研究比例为 0 或 1，已加 {cc} 连续性校正")
    if transform in ("FT", "PAS"):
        notes.append("双反正弦类转换不能直接平均回原尺度，结果表同时给出回转换近似值")
    notes.append("高异质性在患病率类 Meta 分析中常见，建议优先报告预测区间")

    labels = list(study_labels) if study_labels is not None else [f"研究{i + 1}" for i in range(k)]
    return {"yi": yi, "sei": sei, "labels": labels, "measure": transform,
            "log_scale": transform == "logit",
            "transformation": PROP_TRANSFORMS[transform], "notes": notes,
            "n_corrected": corrected, "kind": "proportion"}


def proportion_back_transform(est: float, lo: float, hi: float, transform: str) -> tuple[float, float, float]:
    """把单组率的合并结果回转换到 0–1 比例。"""
    transform = str(transform)
    if transform == "logit":
        f = lambda x: 1 / (1 + math.exp(-x))
        return f(est), f(lo), f(hi)
    if transform in ("FT", "PAS"):
        # 近似：用 sin²(θ/2) 形式把双反正弦和还原为比例
        f = lambda x: math.sin(x / 2) ** 2
        return f(est), f(lo), f(hi)
    return est, lo, hi


# =============================================================================
# 五、相关系数
# =============================================================================
def correlation(r: Sequence[float], n: Sequence[float],
                study_labels: Sequence[str] | None = None) -> dict:
    """相关系数的 Fisher z 转换合并。"""
    r = np.asarray(r, dtype=float)
    n = np.asarray(n, dtype=float)
    k = len(r)
    yi = np.full(k, np.nan)
    sei = np.full(k, np.nan)
    notes = []
    for i in range(k):
        if not (-1 < r[i] < 1) or n[i] < 4:
            notes.append(f"第 {i + 1} 项相关系数为 ±1 或样本量不足，已跳过")
            continue
        yi[i] = 0.5 * math.log((1 + r[i]) / (1 - r[i]))
        sei[i] = 1 / math.sqrt(n[i] - 3)
    labels = list(study_labels) if study_labels is not None else [f"研究{i + 1}" for i in range(k)]
    notes.append("合并结果已由 Fisher z 逆转换为相关系数 r")
    return {"yi": yi, "sei": sei, "labels": labels, "measure": "ZCOR",
            "log_scale": False, "transformation": "Fisher z 转换", "notes": notes,
            "n_corrected": 0, "kind": "correlation"}


def cor_back_transform(est: float, lo: float, hi: float) -> tuple[float, float, float]:
    f = lambda z: (math.exp(2 * z) - 1) / (math.exp(2 * z) + 1)
    return f(est), f(lo), f(hi)


# =============================================================================
# 六、生存数据（HR）
# =============================================================================
def hazard_ratio_from_ci(hr: Sequence[float], ci_low: Sequence[float],
                         ci_high: Sequence[float], labels: Sequence[str] | None = None) -> dict:
    """由已报告的 HR 与 95% CI 直接得到 log HR 与 SE。"""
    hr = np.asarray(hr, dtype=float)
    k = len(hr)
    yi = np.log(np.clip(hr, 1e-12, None))
    sei = np.array([se_from_ci(ci_low[i], ci_high[i], log_scale=True) for i in range(k)])
    return {"yi": yi, "sei": sei,
            "labels": list(labels) if labels else [f"研究{i + 1}" for i in range(k)],
            "measure": "HR", "log_scale": True, "transformation": "log 风险比",
            "notes": ["HR 基于 log 尺度合并，结果已回转换为 HR"], "n_corrected": 0}


def hazard_ratio_from_p(total: Sequence[float], events: Sequence[float],
                        p_logrank: Sequence[float]) -> dict:
    """由 log-rank P 值与事件总数近似反推 log HR 的 SE（Tierney 法简化版）。"""
    yi = np.zeros(len(total), dtype=float)
    sei = np.full(len(total), np.nan)
    for i, (nn, ee, pp) in enumerate(zip(total, events, p_logrank)):
        if not (0 < pp <= 1) or ee <= 0:
            continue
        z = abs(stats.norm_ppf(pp / 2))
        sei[i] = 4.0 / max(z, 1e-9) / math.sqrt(max(ee, 1))
    return {"yi": yi, "sei": sei, "measure": "HR", "log_scale": True,
            "labels": [f"研究{i + 1}" for i in range(len(total))],
            "transformation": "由 log-rank P 值反推（Tierney 近似）",
            "notes": ["该法仅给出 SE，效应量需另行提供；建议优先索取 HR 与 CI"],
            "n_corrected": 0}


# =============================================================================
# 七、诊断准确性（双变量模型）
# =============================================================================
def diagnostic_2x2(tp, fp, fn, tn, labels: Sequence[str] | None = None,
                   cc: float = 0.5) -> dict:
    """由诊断四格表算出各研究的 logit 敏感度/特异度与抽样方差。"""
    tp = np.asarray(tp, dtype=float)
    fp = np.asarray(fp, dtype=float)
    fn = np.asarray(fn, dtype=float)
    tn = np.asarray(tn, dtype=float)
    k = len(tp)
    y1 = np.full(k, np.nan)  # logit 敏感度
    y2 = np.full(k, np.nan)  # logit 特异度
    v1 = np.full(k, np.nan)
    v2 = np.full(k, np.nan)
    corrected = 0
    for i in range(k):
        t, f, m, n = tp[i], fp[i], fn[i], tn[i]
        if (t + m) <= 0 or (f + n) <= 0:
            continue
        if min(t, f, m, n) == 0:
            t, f, m, n = t + cc, f + cc, m + cc, n + cc
            corrected += 1
        sens = t / (t + m)
        spec = n / (f + n)
        y1[i] = math.log(sens / (1 - sens))
        y2[i] = math.log(spec / (1 - spec))
        v1[i] = 1 / t + 1 / m
        v2[i] = 1 / f + 1 / n
    notes = []
    if corrected:
        notes.append(f"{corrected} 项研究存在零格，已加 {cc} 校正（双变量模型对此较敏感）")
    return {"y1": y1, "y2": y2, "v1": v1, "v2": v2,
            "labels": list(labels) if labels else [f"研究{i + 1}" for i in range(k)],
            "notes": notes}

def bivariate_dta(data: dict, max_iter: int = 300, tol: float = 1e-8) -> dict:
    """双变量随机效应模型（Reitsma 型），直接给出合并敏感度、特异度与 AUC。

    实现要点
    --------
    每个研究贡献两个观测（logit 敏感度、logit 特异度），抽样方差已知，
    随机效应协方差矩阵 G 含两个方差与一个相关系数。
    以多元正态的边际似然为目标，逐坐标下降优化（对 G 的三参数稳定可解），
    无需外部优化库。
    """
    y1 = np.asarray(data["y1"], dtype=float)
    y2 = np.asarray(data["y2"], dtype=float)
    v1 = np.asarray(data["v1"], dtype=float)
    v2 = np.asarray(data["v2"], dtype=float)
    ok = np.isfinite(y1) & np.isfinite(y2) & np.isfinite(v1) & np.isfinite(v2)
    y1, y2, v1, v2 = y1[ok], y2[ok], v1[ok], v2[ok]
    k = len(y1)
    if k < 4:
        return {"ok": False, "message": "诊断准确性双变量模型建议至少 4 项研究（当前不足）"}

    def negll(params: np.ndarray) -> float:
        mu1, mu2, l1, l2, zr = params
        t1 = math.exp(l1)
        t2 = math.exp(l2)
        rho = math.tanh(zr) * 0.999
        g11, g22, g12 = t1 * t1, t2 * t2, rho * t1 * t2
        tot = 0.0
        for i in range(k):
            s11, s22 = v1[i] + g11, v2[i] + g22
            s12 = g12
            det = s11 * s22 - s12 * s12
            if det <= 1e-12:
                return 1e12
            d1, d2 = y1[i] - mu1, y2[i] - mu2
            quad = (s22 * d1 * d1 - 2 * s12 * d1 * d2 + s11 * d2 * d2) / det
            tot += 0.5 * (math.log(det) + quad)
        return tot

    p = np.array([
        float(np.mean(y1)), float(np.mean(y2)),
        math.log(max(float(np.var(y1, ddof=1)) - float(np.mean(v1)), 1e-3)),
        math.log(max(float(np.var(y2, ddof=1)) - float(np.mean(v2)), 1e-3)),
        0.0,
    ])
    cur = negll(p)
    steps = np.array([0.4, 0.4, 0.5, 0.5, 0.5])
    for _ in range(max_iter):
        improved = False
        for j in range(5):
            for sign in (1, -1):
                trial = p.copy()
                trial[j] += sign * steps[j]
                val = negll(trial)
                if val < cur - 1e-12:
                    p, cur, improved = trial, val, True
        if not improved:
            steps *= 0.5
            if steps.max() < tol:
                break

    mu1, mu2, l1, l2, zr = p
    t1, t2 = math.exp(l1), math.exp(l2)
    rho = math.tanh(zr) * 0.999

    # 参数的标准误：数值 Hessian 的中心差分
    h = 1e-3
    H = np.zeros((5, 5))
    base = negll(p)
    for i in range(5):
        for j in range(5):
            f_pp = negll(_shift(p, i, h, j, h))
            f_pm = negll(_shift(p, i, h, j, -h))
            f_mp = negll(_shift(p, i, -h, j, h))
            f_mm = negll(_shift(p, i, -h, j, -h))
            H[i, j] = (f_pp - f_pm - f_mp + f_mm) / (4 * h * h)
    try:
        cov = np.linalg.inv(H)
        se_p = np.sqrt(np.clip(np.diag(cov), 0, None))
    except np.linalg.LinAlgError:
        se_p = np.full(5, np.nan)

    f = lambda x: 1 / (1 + math.exp(-x))
    sens, spec = f(mu1), f(mu2)
    ci_sens = (f(mu1 - Z975 * se_p[0]), f(mu1 + Z975 * se_p[0]))
    ci_spec = (f(mu2 - Z975 * se_p[1]), f(mu2 + Z975 * se_p[1]))
    # AUC 由 SROC 曲线积分近似（双变量模型下用 D 参数化）
    auc = _auc_from_bivariate(mu1, mu2, t1, t2, rho)
    lr_pos = sens / (1 - spec) if spec < 1 else math.inf
    lr_neg = (1 - sens) / spec if spec > 0 else math.inf
    dor = (sens / (1 - sens)) / ((1 - spec) / spec) if 0 < spec < 1 and 0 < sens < 1 else math.nan

    return {"ok": True, "k": k, "sensitivity": sens, "sens_ci": ci_sens,
            "specificity": spec, "spec_ci": ci_spec, "auc": auc,
            "lr_pos": lr_pos, "lr_neg": lr_neg, "dor": dor,
            "tau1": t1, "tau2": t2, "rho": rho,
            "loglik": -base,
            "notes": ["双变量模型同时考虑敏感度与特异度间的负相关，避免分别合并的偏倚",
                      "AUC 由 SROC 曲线近似积分得到，可与 HSROC 结果相互参照"]}


def _shift(p: np.ndarray, i: int, di: float, j: int, dj: float) -> np.ndarray:
    q = p.copy()
    q[i] += di
    q[j] += dj
    return q


def _auc_from_bivariate(mu1: float, mu2: float, t1: float, t2: float, rho: float) -> float:
    """由双变量模型的 SROC 曲线解析式计算曲线下面积。

    记 y1 = logit(敏感度) ~ (mu1, t1²)，y2 = logit(特异度) ~ (mu2, t2²)，
    二者相关 rho。令 w = logit(FPR) = -y2，则 Cov(y1, w) = -rho*t1*t2。
    对 y1 关于 w 回归得 SROC 直线：
        logit(TPR) = mu1 + slope * (w + mu2)，  slope = -rho * t1 / t2
    在 FPR ∈ (0,1) 上对 TPR 做 Simpson 数值积分。临界情形（无判别力）返回 0.5。
    """
    if t2 <= 1e-12:
        return 0.5
    slope = -rho * t1 / t2
    n = 400
    lo, hi = -12.0, 12.0
    step = (hi - lo) / n
    area = 0.0
    for i in range(n + 1):
        w = lo + i * step                       # logit(FPR)
        weight = 1.0 if i in (0, n) else (4.0 if i % 2 else 2.0)
        fpr = 1.0 / (1.0 + math.exp(-w))
        dens = fpr * (1.0 - fpr)                # dFPR / dw
        tpr = 1.0 / (1.0 + math.exp(-(mu1 + slope * (w + mu2))))
        area += weight * tpr * dens
    area *= step / 3.0
    return float(max(0.5, min(1.0, area)))


# =============================================================================
# 八、剂量反应（两步法）
# =============================================================================
def dose_response(
    doses: Sequence[Sequence[float]],
    cases: Sequence[Sequence[float]],
    totals: Sequence[Sequence[float]],
    study_labels: Sequence[str] | None = None,
    transform: str = "loglinear",
) -> dict:
    """剂量反应 Meta 分析的两步法（Greenland & Longnecker）。

    第一步：在每个研究内部，用各剂量组的 log 相对风险对剂量做加权最小二乘，
            得到每研究的斜率（每单位剂量的 log RR）。
    第二步：对各研究斜率做随机效应合并。

    doses/cases/totals 为"每研究一个序列"的嵌套结构，第一组视为参照组。
    """
    k = len(doses)
    slopes = np.full(k, np.nan)
    se_slopes = np.full(k, np.nan)
    notes: list[str] = []
    for i in range(k):
        d = np.asarray(doses[i], dtype=float)
        c = np.asarray(cases[i], dtype=float)
        n = np.asarray(totals[i], dtype=float)
        if len(d) < 2 or len(d) != len(c) or len(d) != len(n):
            notes.append(f"第 {i + 1} 项剂量组数据不完整，已跳过")
            continue
        if n[0] <= 0 or c[0] <= 0:
            notes.append(f"第 {i + 1} 项参照组事件数为 0，已跳过")
            continue
        p0 = c[0] / n[0]
        if p0 <= 0 or p0 >= 1:
            continue
        y = []
        v = []
        for j in range(1, len(d)):
            if n[j] <= 0 or c[j] <= 0:
                y.append(np.nan)
                v.append(np.nan)
                continue
            pj = c[j] / n[j]
            y.append(math.log(pj / (1 - pj)) - math.log(p0 / (1 - p0)))
            v.append(1 / c[j] + 1 / (n[j] - c[j]) + 1 / c[0] + 1 / (n[0] - c[0]))
        y = np.asarray(y, dtype=float)
        v = np.asarray(v, dtype=float)
        dd = d[1:] - d[0]
        ok = np.isfinite(y) & np.isfinite(v) & (v > 0) & (dd != 0)
        if ok.sum() < 2:
            notes.append(f"第 {i + 1} 项有效剂量组不足 2 个，已跳过")
            continue
        w = 1.0 / v[ok]
        x = dd[ok]
        yy = y[ok]
        sw = w.sum()
        xbar = float((w * x).sum() / sw)
        ybar = float((w * yy).sum() / sw)
        sxx = float((w * (x - xbar) ** 2).sum())
        if sxx <= 0:
            continue
        slopes[i] = float((w * (x - xbar) * (yy - ybar)).sum() / sxx)
        se_slopes[i] = math.sqrt(1.0 / sxx)

    labels = list(study_labels) if study_labels is not None else [f"研究{i + 1}" for i in range(k)]
    valid = np.isfinite(slopes) & np.isfinite(se_slopes)
    notes.append("本结果为线性剂量反应斜率；非线性（样条）分析需在 R 中用 dosresmeta 完成")
    return {"yi": slopes, "sei": se_slopes, "labels": labels, "measure": "SLOPE",
            "log_scale": False, "transformation": "每单位剂量的 log RR 斜率（两步法）",
            "notes": notes, "n_corrected": 0, "n_valid": int(valid.sum()),
            "kind": "dose_response"}


# =============================================================================
# 九、网状 Meta 的间接比较（Bucher 法）
# =============================================================================
def indirect_comparison(direct: dict, ind_a: dict, ind_b: dict) -> dict:
    """Bucher 间接比较：AB = AC - BC，并与直接证据做一致性 Z 检验。"""
    diff = ind_a["estimate"] - ind_b["estimate"]
    se_ind = math.sqrt(ind_a["se"] ** 2 + ind_b["se"] ** 2)
    out = {"indirect_estimate": diff, "indirect_se": se_ind,
           "indirect_ci": (diff - Z975 * se_ind, diff + Z975 * se_ind)}
    if direct and np.isfinite(direct.get("estimate", math.nan)):
        se_d = math.sqrt(se_ind**2 + direct["se"] ** 2)
        z = (direct["estimate"] - diff) / se_d if se_d > 0 else math.nan
        out.update({"direct_estimate": direct["estimate"],
                    "consistency_z": z, "consistency_p": 2 * stats.norm_sf(abs(z)) if np.isfinite(z) else math.nan,
                    "note": "P<0.05 提示直接与间接证据存在不一致"})
    else:
        out["note"] = "仅有间接证据，无法检验一致性"
    return out