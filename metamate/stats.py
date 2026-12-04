"""MetaMate 统计引擎。

设计原则
--------
1. **零第三方统计依赖**：只依赖 numpy，正态/t/χ² 分布函数自行实现，
   避免部署环境缺 scipy 时整个应用崩溃。
2. **方法学对齐**：异质性方差估计器（DL / REML / PM / HS / SJ / HE）、
   Hartung-Knapp-Sidik-Jonkman 校正、预测区间、Egger / Begg / Harbord /
   trim-and-fill / PET-PEESE、留一法、累积、亚组、Meta 回归，
   均按 Cochrane Handbook v6 与 metafor / meta 包的口径实现。
3. **数值稳健**：零方差、单研究、τ²=0 等边界情况显式处理，不外抛异常。

术语约定
--------
yi : 各研究的效应量（log 尺度或原始尺度，由调用方保证一致）
sei: 对应标准误；vi = sei²
"""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np

SQRT2 = math.sqrt(2.0)

# =============================================================================
# 一、分布函数（Numerical Recipes 口径，精度 1e-12 量级）
# =============================================================================


def norm_cdf(x: float) -> float:
    """标准正态分布函数。"""
    return 0.5 * math.erfc(-x / SQRT2)


def norm_sf(x: float) -> float:
    """标准正态上尾概率。"""
    return 0.5 * math.erfc(x / SQRT2)


def norm_ppf(p: float, lo: float = -40.0, hi: float = 40.0) -> float:
    """标准正态分位数（二分法，单调可靠，无需查表系数）。"""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf
    for _ in range(120):
        mid = 0.5 * (lo + hi)
        if norm_cdf(mid) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _betacf(a: float, b: float, x: float) -> float:
    """不完全 Beta 函数的连分式（Lentz 算法）。"""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < 1e-14:
            break
    return h


def betainc_I(a: float, b: float, x: float) -> float:
    """正则化不完全 Beta 函数 I_x(a, b)。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbeta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(lbeta + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def t_cdf(t: float, df: float) -> float:
    """t 分布函数。"""
    if df <= 0:
        return math.nan
    if math.isinf(t):
        return 0.0 if t < 0 else 1.0
    x = df / (df + t * t)
    tail = 0.5 * betainc_I(df / 2.0, 0.5, x)
    return 1.0 - tail if t > 0 else tail


def t_sf(t: float, df: float) -> float:
    """t 分布上尾概率。"""
    return 1.0 - t_cdf(t, df)


def t_p_two(t: float, df: float) -> float:
    """t 检验双侧 p 值。"""
    if df <= 0 or math.isnan(t):
        return math.nan
    return 2.0 * t_sf(abs(t), df)


def t_ppf(p: float, df: float) -> float:
    """t 分位数（二分法）。"""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf
    lo, hi = -200.0, 200.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _gammainc_P(a: float, x: float) -> float:
    """正则化下不完全 Gamma 函数 P(a, x)。"""
    if x <= 0.0:
        return 0.0
    gln = math.lgamma(a)
    if x < a + 1.0:
        ap, s, d = a, 1.0 / a, 1.0 / a
        for _ in range(1000):
            ap += 1.0
            d *= x / ap
            s += d
            if abs(d) < abs(s) * 1e-16:
                break
        return s * math.exp(-x + a * math.log(x) - gln)
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1e300
    d = 1.0 / b if abs(b) > tiny else 1e300
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < 1e-16:
            break
    q = math.exp(-x + a * math.log(x) - gln) * h
    return 1.0 - q


def chi2_cdf(x: float, df: float) -> float:
    """χ² 分布函数。"""
    if x <= 0:
        return 0.0
    return _gammainc_P(df / 2.0, x / 2.0)


def chi2_sf(x: float, df: float) -> float:
    """χ² 上尾概率（Q 检验用）。"""
    return 1.0 - chi2_cdf(x, df)


def chi2_ppf(p: float, df: float) -> float:
    """χ² 分位数（二分法）。"""
    if p <= 0.0:
        return 0.0
    hi = max(10.0, df * 4.0)
    while chi2_cdf(hi, df) < p and hi < 1e7:
        hi *= 2.0
    lo = 0.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if chi2_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


# =============================================================================
# 二、异质性方差 τ² 的估计器
# =============================================================================
TAU2_METHODS = {
    "DL": "DerSimonian-Laird（默认，Cochrane 传统口径）",
    "REML": "限制性最大似然（连续结局首选，偏倚更小）",
    "PM": "Paule-Mandel（对二分类数据更稳健）",
    "HS": "Hunter-Schmidt",
    "SJ": "Sidik-Jonkman（可与 HKSJ 联用）",
    "HE": "Hedges（基于无偏方差）",
}


def _wls_mean(y: np.ndarray, w: np.ndarray) -> float:
    sw = w.sum()
    if sw <= 0:
        return float(np.mean(y))
    return float((w * y).sum() / sw)


def tau2_dl(y: np.ndarray, v: np.ndarray) -> float:
    """DerSimonian-Laird 矩估计。"""
    k = len(y)
    if k < 2:
        return 0.0
    w = 1.0 / v
    sw = w.sum()
    ybar = _wls_mean(y, w)
    Q = float((w * (y - ybar) ** 2).sum())
    C = sw - float((w**2).sum()) / sw
    if C <= 0:
        return 0.0
    return max(0.0, (Q - (k - 1)) / C)


def tau2_reml(y: np.ndarray, v: np.ndarray, max_iter: int = 500, tol: float = 1e-10) -> float:
    """限制性最大似然（Fisher scoring 迭代，metafor 同口径）。"""
    k = len(y)
    if k < 2:
        return 0.0
    tau2 = tau2_dl(y, v)
    for _ in range(max_iter):
        w = 1.0 / (v + tau2)
        sw = w.sum()
        ybar = _wls_mean(y, w)
        # 得分函数与期望信息（REML）
        u = -sw + float((w**2).sum()) / sw + float((w**2 * (y - ybar) ** 2).sum())
        info = float((w**2).sum()) - float((w**3).sum()) / sw
        if info <= 0:
            break
        new = tau2 + u / info
        if new < 0:
            new = 0.0
        if abs(new - tau2) < tol:
            tau2 = new
            break
        tau2 = new
    return float(tau2)


def tau2_pm(y: np.ndarray, v: np.ndarray) -> float:
    """Paule-Mandel 迭代估计：解 Q(τ²) = k-1。"""
    k = len(y)
    if k < 2:
        return 0.0

    def q_gap(t2: float) -> float:
        w = 1.0 / (v + t2)
        ybar = _wls_mean(y, w)
        return float((w * (y - ybar) ** 2).sum()) - (k - 1)

    if q_gap(0.0) <= 0:
        return 0.0
    lo, hi = 0.0, 1.0
    while q_gap(hi) > 0 and hi < 1e8:
        hi *= 2.0
    for _ in range(300):
        mid = 0.5 * (lo + hi)
        if q_gap(mid) > 0:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def tau2_hs(y: np.ndarray, v: np.ndarray) -> float:
    """Hunter-Schmidt 估计。"""
    k = len(y)
    if k < 1:
        return 0.0
    w = 1.0 / v
    ybar = _wls_mean(y, w)
    Q = float((w * (y - ybar) ** 2).sum())
    sw = w.sum()
    if sw <= 0:
        return 0.0
    return max(0.0, (Q - k) / sw)


def tau2_sj(y: np.ndarray, v: np.ndarray) -> float:
    """Sidik-Jonkman 估计（以固定效应加权均值为中心）。"""
    k = len(y)
    if k < 2:
        return 0.0
    w = 1.0 / v
    ybar = _wls_mean(y, w)
    return max(0.0, float(((y - ybar) ** 2).sum()) / (k - 1))


def tau2_he(y: np.ndarray, v: np.ndarray) -> float:
    """Hedges 估计（基于无偏方差分量）。"""
    k = len(y)
    if k < 2:
        return 0.0
    w = 1.0 / v
    ybar = _wls_mean(y, w)
    num = float((w * (y - ybar) ** 2).sum()) - (k - 1)
    denom = w.sum() - float((w**2).sum()) / w.sum()
    if denom <= 0:
        return 0.0
    return max(0.0, num / denom)


_TAU2_FUNCS = {
    "DL": tau2_dl,
    "REML": tau2_reml,
    "PM": tau2_pm,
    "HS": tau2_hs,
    "SJ": tau2_sj,
    "HE": tau2_he,
}


def estimate_tau2(y, v, method: str = "DL") -> float:
    """统一入口：按方法名估计 τ²，未知方法回落到 DL。"""
    func = _TAU2_FUNCS.get(str(method).upper(), tau2_dl)
    return float(func(np.asarray(y, dtype=float), np.asarray(v, dtype=float)))


# =============================================================================
# 三、合并效应量
# =============================================================================
def pool(
    yi: Sequence[float],
    sei: Sequence[float],
    method: str = "DL",
    model: str = "random",
    hksj: bool = True,
    alpha: float = 0.05,
    roeve_adjust: bool = True,
) -> dict:
    """合并效应量。

    参数
    ----
    method : τ² 估计器，见 TAU2_METHODS
    model  : "random"（随机效应）或 "fixed"（固定效应 / 共通效应）
    hksj   : 是否使用 Hartung-Knapp-Sidik-Jonkman 校正（研究数少时强烈推荐）
    roeve_adjust : HKSJ 置信区间窄于经典区间时，取两者中较宽者（Röver 2015）

    返回
    ----
    dict：estimate / se / ci_low / ci_high / stat / p / tau2 / Q / df / p_Q /
          I2 / I2_low / I2_high / H2 / pi_low / pi_high / k / method / model
    """
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    ok = np.isfinite(y) & np.isfinite(se) & (se > 0)
    y, se = y[ok], se[ok]
    k = len(y)
    out = {
        "k": k,
        "method": method,
        "model": model,
        "hksj": bool(hksj and model == "random" and k >= 2),
        "estimate": math.nan,
        "se": math.nan,
        "ci_low": math.nan,
        "ci_high": math.nan,
        "stat": math.nan,
        "p": math.nan,
        "tau2": 0.0,
        "Q": math.nan,
        "df": max(k - 1, 0),
        "p_Q": math.nan,
        "I2": 0.0,
        "I2_low": math.nan,
        "I2_high": math.nan,
        "H2": 1.0,
        "pi_low": math.nan,
        "pi_high": math.nan,
        "warn": [],
    }
    if k == 0:
        out["warn"].append("无可用研究（缺少有效效应量与标准误）")
        return out

    v = se**2
    w_fixed = 1.0 / v
    est_fixed = _wls_mean(y, w_fixed)
    se_fixed = math.sqrt(1.0 / w_fixed.sum()) if w_fixed.sum() > 0 else math.nan

    # ---- 异质性与 I² ----
    if k >= 2:
        Q = float((w_fixed * (y - est_fixed) ** 2).sum())
        dfree = k - 1
        p_Q = chi2_sf(Q, dfree)
        i2 = max(0.0, (Q - dfree) / Q) if Q > 0 else 0.0
        h2 = Q / dfree if dfree > 0 else 1.0
        i2_low = max(0.0, 1.0 - chi2_ppf(1 - alpha / 2, dfree) / Q) if Q > 0 else 0.0
        i2_high = max(0.0, 1.0 - chi2_ppf(alpha / 2, dfree) / Q) if Q > 0 else 0.0
        out.update({"Q": Q, "p_Q": p_Q, "I2": i2, "H2": h2,
                    "I2_low": min(i2_low, i2), "I2_high": max(i2_high, i2)})
    else:
        out["warn"].append("仅 1 项研究，无法估计异质性，结果等同于该研究本身")

    # ---- 随机效应 ----
    if model == "fixed" or k == 1:
        est, se_est, dfree_use = est_fixed, se_fixed, (k - 1 if k > 1 else 0)
        out["tau2"] = 0.0
    else:
        tau2 = estimate_tau2(y, v, method)
        out["tau2"] = tau2
        w = 1.0 / (v + tau2)
        est = _wls_mean(y, w)
        sw = w.sum()
        se_classic = math.sqrt(1.0 / sw) if sw > 0 else math.nan
        se_est = se_classic
        if hksj and k >= 2:
            resid = float((w * (y - est) ** 2).sum())
            se_hk = math.sqrt(resid / ((k - 1) * sw)) if sw > 0 else se_classic
            if not np.isfinite(se_hk):
                se_hk = se_classic
            if roeve_adjust:
                se_est = max(se_hk, se_classic)
            else:
                se_est = se_hk
            dfree_use = k - 1
            out["warn"].append("已启用 HKSJ 校正（t 分布近似，更保守）")
        else:
            dfree_use = 0  # 用正态近似
        out["se_classic"] = se_classic

    # ---- 置信区间 ----
    if dfree_use > 0:
        crit = t_ppf(1 - alpha / 2, dfree_use)
        p_val = t_p_two(est / se_est, dfree_use) if se_est > 0 else math.nan
    else:
        crit = norm_ppf(1 - alpha / 2)
        p_val = 2 * norm_sf(abs(est / se_est)) if se_est and se_est > 0 else math.nan

    out.update({
        "estimate": float(est),
        "se": float(se_est),
        "ci_low": float(est - crit * se_est) if np.isfinite(se_est) else math.nan,
        "ci_high": float(est + crit * se_est) if np.isfinite(se_est) else math.nan,
        "stat": float(est / se_est) if se_est else math.nan,
        "p": float(p_val),
    })

    # ---- 预测区间（Cochrane 推荐 t_{k-2}） ----
    if model != "fixed" and k >= 3:
        df_pi = k - 2
        t_pi = t_ppf(1 - alpha / 2, df_pi)
        half = t_pi * math.sqrt(out["tau2"] + out["se"] ** 2)
        out["pi_low"] = float(est - half)
        out["pi_high"] = float(est + half)
        out["pi_df"] = df_pi
    elif model != "fixed" and k == 2:
        out["warn"].append("研究数 < 3，预测区间不可靠（未输出）")

    return out


# =============================================================================
# 四、敏感性分析
# =============================================================================
def leave_one_out(yi, sei, method: str = "DL", model: str = "random", hksj: bool = True) -> list[dict]:
    """留一法：逐项剔除后重新合并，识别驱动结论的单项研究。"""
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    k = len(y)
    rows = []
    for i in range(k):
        mask = np.ones(k, dtype=bool)
        mask[i] = False
        if mask.sum() < 1:
            continue
        res = pool(y[mask], se[mask], method=method, model=model, hksj=hksj)
        rows.append({"omitted_index": i, **{kk: res[kk] for kk in
                     ("k", "estimate", "se", "ci_low", "ci_high", "p", "tau2", "I2")}})
    return rows


def cumulative(yi, sei, labels=None, order=None, method: str = "DL", model: str = "random") -> list[dict]:
    """累积 Meta 分析：按给定顺序逐项累加（常用于按发表年份展示证据演进）。"""
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    idx = list(range(len(y))) if order is None else list(order)
    rows = []
    for step in range(1, len(idx) + 1):
        sel = idx[:step]
        res = pool(y[sel], se[sel], method=method, model=model, hksj=False)
        label = labels[sel[-1]] if labels is not None else f"#{sel[-1] + 1}"
        rows.append({"added": label, "n_included": step,
                     **{kk: res[kk] for kk in ("estimate", "se", "ci_low", "ci_high", "p", "tau2", "I2")}})
    return rows


def subgroup(yi, sei, groups, method: str = "DL", model: str = "random", hksj: bool = True) -> dict:
    """亚组分析：组内合并 + Q_between（组间差异）检验。"""
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    g = np.asarray(groups, dtype=object)
    levels = [lv for lv in _unique_keep_order(g) if str(lv) != "" and str(lv).lower() != "nan"]
    if len(levels) < 2:
        return {"ok": False, "levels": [], "q_between": math.nan, "p_between": math.nan, "df": 0,
                "message": "分组变量有效水平少于 2 个，无法做组间比较"}

    per_level = []
    for lv in levels:
        mask = g == lv
        res = pool(y[mask], se[mask], method=method, model=model, hksj=hksj)
        per_level.append({"level": str(lv), **{kk: res[kk] for kk in
                          ("k", "estimate", "se", "ci_low", "ci_high", "p", "tau2", "I2")}})

    # Q_between：以各组随机效应估计的加权（1/se²）离差计算
    valid = [r for r in per_level if np.isfinite(r["estimate"]) and np.isfinite(r["se"]) and r["se"] > 0]
    if len(valid) >= 2:
        w = np.array([1.0 / r["se"] ** 2 for r in valid])
        e = np.array([r["estimate"] for r in valid])
        pooled_btw = float((w * e).sum() / w.sum())
        q_between = float((w * (e - pooled_btw) ** 2).sum())
        df_btw = len(valid) - 1
        p_between = chi2_sf(q_between, df_btw)
    else:
        q_between, p_between, df_btw = math.nan, math.nan, 0

    return {"ok": True, "levels": per_level, "q_between": q_between,
            "p_between": p_between, "df": df_btw, "message": ""}


def _unique_keep_order(arr) -> list:
    seen, out = set(), []
    for x in arr:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def meta_regression(yi, sei, covariates: dict, method: str = "REML", hksj: bool = True) -> dict:
    """加权最小二乘 Meta 回归（协变量可为连续或 0/1 哑变量）。

    τ² 采用残差法迭代（与 metafor 的 rma 口径一致：τ² 用残差矩估计）。
    """
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    k = len(y)
    names = ["(截距)"] + list(covariates.keys())
    X_cols = [np.ones(k)]
    for key, val in covariates.items():
        col = np.asarray(val, dtype=float)
        if len(col) != k:
            return {"ok": False, "message": f"协变量 {key} 长度与效应量不一致"}
        X_cols.append(col)
    X = np.column_stack(X_cols)
    p = X.shape[1]
    if k <= p:
        return {"ok": False, "message": f"研究数 {k} 不足以估计 {p} 个参数（每个协变量建议 ≥10 项研究）"}
    if k < 10:
        note = "研究数 < 10，Meta 回归功效不足，结论仅供参考"
    else:
        note = ""

    v = se**2
    tau2 = tau2_reml(y, v, max_iter=300)
    beta = None
    for _ in range(200):
        w = 1.0 / (v + tau2)
        XtW = X.T * w
        XtWX = XtW @ X
        try:
            beta = np.linalg.solve(XtWX, XtW @ y)
        except np.linalg.LinAlgError:
            return {"ok": False, "message": "协变量存在共线性，无法求解（请移除重复/完全相关的变量）"}
        resid = y - X @ beta
        q_res = float((w * resid**2).sum())
        df_res = k - p
        # 残差矩估计更新 τ²（metafor rma 口径）
        new_tau2 = max(0.0, (q_res - df_res) / float(w.sum()))
        if abs(new_tau2 - tau2) < 1e-9:
            tau2 = new_tau2
            break
        tau2 = new_tau2

    w = 1.0 / (v + tau2)
    XtW = X.T * w
    XtWX = XtW @ X
    cov = np.linalg.inv(XtWX)
    beta = cov @ (XtW @ y)
    resid = y - X @ beta
    q_e = float((w * resid**2).sum())
    df_e = k - p
    sigma2 = q_e / df_e if df_e > 0 else math.nan
    if hksj and df_e > 0:
        cov_scaled = cov * sigma2  # HKSJ 型稳健方差
        df_use = df_e
    else:
        cov_scaled = cov
        df_use = 0
    se_beta = np.sqrt(np.clip(np.diag(cov_scaled), 0, None))

    coefs = []
    for i, nm in enumerate(names):
        b, s = float(beta[i]), float(se_beta[i])
        if df_use > 0:
            pv = t_p_two(b / s, df_use) if s > 0 else math.nan
            crit = t_ppf(0.975, df_use)
        else:
            pv = 2 * norm_sf(abs(b / s)) if s > 0 else math.nan
            crit = norm_ppf(0.975)
        coefs.append({"term": nm, "estimate": b, "se": s,
                      "ci_low": b - crit * s, "ci_high": b + crit * s, "p": pv})

    # 模型整体检验与 R²（相对同模型 τ² 的降低比例）
    tau2_null = estimate_tau2(y, v, "REML")
    r2 = max(0.0, min(1.0, (tau2_null - tau2) / tau2_null)) if tau2_null > 0 else math.nan
    qm = float((beta[1:] @ np.linalg.solve(cov[1:, 1:], beta[1:]))) if p > 1 else math.nan
    df_m = p - 1

    return {"ok": True, "coefficients": coefs, "tau2_residual": float(tau2),
            "tau2_total": float(tau2_null), "R2": r2,
            "Q_model": qm, "df_model": df_m,
            "p_model": chi2_sf(qm, df_m) if df_m > 0 and np.isfinite(qm) else math.nan,
            "residual_Q": q_e, "residual_df": df_e, "note": note}


# =============================================================================
# 五、发表偏倚与小样本效应
# =============================================================================
def egger_test(yi, sei, alpha: float = 0.05) -> dict:
    """Egger 线性回归检验（截距偏离 0 = 存在小样本效应）。

    回归式：y_i / se_i = b0 + b1 * (1 / se_i)，权重 = 1/se_i²。
    """
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    k = len(y)
    if k < 3:
        return {"ok": False, "message": "研究数 < 3，Egger 检验功效不足（Cochrane 建议 ≥10 项）"}
    X = np.column_stack([np.ones(k), 1.0 / se])
    yy = y / se
    w = 1.0 / se**2
    XtW = X.T * w
    XtWX = XtW @ X
    try:
        cov = np.linalg.inv(XtWX)
    except np.linalg.LinAlgError:
        return {"ok": False, "message": "Egger 回归奇异，无法估计"}
    beta = cov @ (XtW @ yy)
    resid = yy - X @ beta
    df_e = k - 2
    sigma2 = float((w * resid**2).sum()) / df_e if df_e > 0 else math.nan
    se_beta = np.sqrt(np.clip(np.diag(cov * sigma2), 0, None))
    t_val = beta[0] / se_beta[0] if se_beta[0] > 0 else math.nan
    p_val = t_p_two(t_val, df_e)
    out = {"ok": True, "intercept": float(beta[0]), "slope": float(beta[1]),
           "se_intercept": float(se_beta[0]), "t": float(t_val), "p": float(p_val),
           "df": df_e,
           "message": "" if k >= 10 else f"仅 {k} 项研究，Egger 检验检出偏倚的功效很低（建议 ≥10）"}
    out["suggest_bias"] = bool(p_val < alpha) if np.isfinite(p_val) else None
    return out


def begg_test(yi, sei) -> dict:
    """Begg 秩相关检验（Kendall's τ）。"""
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    k = len(y)
    if k < 4:
        return {"ok": False, "message": "研究数 < 4，Begg 检验不适用"}
    tau2 = tau2_dl(y, se**2)
    w = 1.0 / (se**2 + tau2)
    ybar = _wls_mean(y, w)
    resid = y - ybar
    # Kendall tau：效应量标准化残差 vs 方差
    tau = _kendall_tau(resid, se**2)
    var_tau = 2.0 * (2 * k + 5) / (9.0 * k * (k - 1))
    z = tau / math.sqrt(var_tau) if var_tau > 0 else math.nan
    p_val = 2 * norm_sf(abs(z))
    return {"ok": True, "kendall_tau": float(tau), "z": float(z), "p": float(p_val),
            "message": ""}


def _kendall_tau(a: np.ndarray, b: np.ndarray) -> float:
    n = len(a)
    conc = disc = 0
    for i in range(n):
        for j in range(i + 1, n):
            s = (a[i] - a[j]) * (b[i] - b[j])
            if s > 0:
                conc += 1
            elif s < 0:
                disc += 1
    denom = n * (n - 1) / 2.0
    return (conc - disc) / denom if denom > 0 else math.nan


def harbord_test(a, n1, c, n2) -> dict:
    """Harbord 检验：二分类数据的发表偏倚检验（比 Egger 更适口 OR）。

    a/n1 为处理组事件/总数，c/n2 为对照组事件/总数。
    """
    a = np.asarray(a, dtype=float)
    n1 = np.asarray(n1, dtype=float)
    c = np.asarray(c, dtype=float)
    n2 = np.asarray(n2, dtype=float)
    k = len(a)
    if k < 3:
        return {"ok": False, "message": "研究数 < 3，Harbord 检验功效不足"}
    # 连续性校正，避免除零
    corr = 0.5 * ((a == 0) | (c == 0) | (n1 == a) | (n2 == c))
    a2, c2 = a + corr, c + corr
    n1b, n2b = n1 + 2 * corr, n2 + 2 * corr
    odds = a2 * (n2b - c2) / (n1b * c2)
    v = 1.0 / a2 + 1.0 / c2 + 1.0 / (n1b - a2) + 1.0 / (n2b - c2)
    # Harbord 的 score 检验：以 log OR 的 z 值对精度做加权回归，截距偏离 0 提示小样本效应
    z_i = np.log(odds) / np.sqrt(v)
    prec = 1.0 / np.sqrt(v)
    X = np.column_stack([np.ones(k), prec])
    w = 1.0 / v
    XtW = X.T * w
    try:
        beta = np.linalg.solve(XtW @ X, XtW @ z_i)
        cov = np.linalg.inv(XtW @ X)
    except np.linalg.LinAlgError:
        return {"ok": False, "message": "Harbord 回归奇异，无法估计"}
    resid = z_i - X @ beta
    df_e = k - 2
    sigma2 = float((w * resid**2).sum()) / df_e if df_e > 0 else math.nan
    se_b0 = math.sqrt(max(cov[0, 0] * sigma2, 0)) if sigma2 == sigma2 else math.nan
    z_stat = beta[0] / se_b0 if se_b0 and se_b0 > 0 else math.nan
    p_val = 2 * norm_sf(abs(z_stat))
    return {"ok": True, "intercept": float(beta[0]), "z": float(z_stat),
            "p": float(p_val), "message": "Harbord 检验基于 score 统计量，适用于 OR/RR"}


def trim_and_fill(yi, sei, method: str = "DL", side: str = "auto", max_iter: int = 100) -> dict:
    """Duval-Tweedie trim-and-fill：估计缺失研究数并校正合并效应。"""
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    k0 = len(y)
    if k0 < 3:
        return {"ok": False, "message": "研究数 < 3，trim-and-fill 不适用"}

    if side == "auto":
        eg = egger_test(y, se)
        side = "right" if (eg.get("ok") and eg.get("intercept", 0) > 0) else "left"
    sign = 1.0 if side == "right" else -1.0

    y_f, se_f = np.array(y, dtype=float), np.array(se, dtype=float)
    l0_prev = -1
    l0 = 0
    for _ in range(max_iter):
        res = pool(y_f, se_f, method=method, model="random", hksj=False)
        theta = res["estimate"]
        if not np.isfinite(theta):
            break
        e = y_f - theta
        # 被截断侧为 sign 方向 → 观测样本在相反侧偏多
        ecc = -sign * e
        order = np.argsort(ecc)
        ranks = np.empty(len(ecc))
        ranks[order] = np.arange(1, len(ecc) + 1)
        n = len(ecc)
        sn = float(ranks.sum()) - n * (n + 1) / 2.0
        est_l0 = (4.0 * sn - n * (n + 1)) / (2.0 * n - 1.0)
        l0 = int(max(0, round(est_l0)))
        if l0 == l0_prev:
            break
        l0_prev = l0
        # 镜像填充：取观测集中侧最极端的 l0 项
        if l0 > 0:
            idx_sorted = np.argsort(ecc)[::-1][:l0]
            y_f = np.concatenate([y, 2 * theta - y[idx_sorted]])
            se_f = np.concatenate([se, se[idx_sorted]])
        else:
            y_f, se_f = np.array(y, dtype=float), np.array(se, dtype=float)

    orig = pool(y, se, method=method, model="random", hksj=False)
    adj = pool(y_f, se_f, method=method, model="random", hksj=False)
    return {"ok": True, "missing_estimated": int(l0), "side": side,
            "estimate_original": orig["estimate"], "estimate_adjusted": adj["estimate"],
            "ci_low_adjusted": adj["ci_low"], "ci_high_adjusted": adj["ci_high"],
            "k_filled": len(y_f), "message": ""}


def pet_peese(yi, sei) -> dict:
    """PET-PEESE：条件于 SE=0 的效应估计，用于偏倚校正后的结论判断。"""
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    k = len(y)
    if k < 3:
        return {"ok": False, "message": "研究数 < 3，PET-PEESE 不适用"}

    def wls(xcol):
        X = np.column_stack([np.ones(k), xcol])
        w = 1.0 / se**2
        XtW = X.T * w
        try:
            cov = np.linalg.inv(XtW @ X)
        except np.linalg.LinAlgError:
            return None
        b = cov @ (XtW @ y)
        resid = y - X @ b
        df_e = k - 2
        sigma2 = float((w * resid**2).sum()) / df_e if df_e > 0 else math.nan
        se_b = math.sqrt(max(cov[0, 0] * sigma2, 0))
        p = t_p_two(b[0] / se_b, df_e) if se_b > 0 else math.nan
        return {"effect": float(b[0]), "se": float(se_b), "p": float(p)}

    pet = wls(se)
    peese = wls(se**2)
    if pet is None or peese is None:
        return {"ok": False, "message": "回归奇异，无法估计"}
    use_peese = bool(pet["p"] < 0.05 and pet["effect"] > 0)
    chosen = peese if use_peese else pet
    return {"ok": True, "pet": pet, "peese": peese, "selected": "PEESE" if use_peese else "PET",
            "effect": chosen["effect"], "se": chosen["se"], "p": chosen["p"],
            "message": "PET 显著时采用 PEESE 估计（条件效应更稳健）"}


def fail_safe_n(yi, sei) -> dict:
    """Rosenthal 失安全数：还需多少项零结果研究才能推翻结论。"""
    y = np.asarray(yi, dtype=float)
    se = np.asarray(sei, dtype=float)
    k = len(y)
    if k < 2:
        return {"ok": False, "message": "研究数不足"}
    z = y / se
    nfs = (float(z.sum()) ** 2) / 2.706 - k
    thresh = 5 * k + 10
    return {"ok": True, "nfs": max(0.0, nfs), "threshold": thresh,
            "robust": bool(nfs > thresh),
            "message": f"失安全数 {max(0.0, nfs):.0f}，"
                       f"{'超过' if nfs > thresh else '低于'} 5k+10={thresh} 的经验阈值"}


# =============================================================================
# 六、一致性（双人筛选）
# =============================================================================
def cohen_kappa(r1: Sequence, r2: Sequence) -> dict:
    """Cohen's kappa：两名评价者分类一致性。"""
    a = [str(x) for x in r1]
    b = [str(x) for x in r2]
    n = min(len(a), len(b))
    if n == 0:
        return {"ok": False, "message": "无配对数据"}
    a, b = a[:n], b[:n]
    cats = _unique_keep_order(a + b)
    po = sum(1 for i in range(n) if a[i] == b[i]) / n
    pe = sum((a.count(c) / n) * (b.count(c) / n) for c in cats)
    kappa = (po - pe) / (1 - pe) if pe < 1 else math.nan
    if not np.isfinite(kappa):
        interp = "无法计算"
    elif kappa < 0.21:
        interp = "轻微一致"
    elif kappa < 0.41:
        interp = "一般一致"
    elif kappa < 0.61:
        interp = "中等一致"
    elif kappa < 0.81:
        interp = "高度一致"
    else:
        interp = "几乎完全一致"
    return {"ok": True, "kappa": float(kappa), "po": float(po), "pe": float(pe),
            "n": n, "interpretation": interp,
            "message": "Landis & Koch 分级；系统评价通常要求 κ ≥ 0.6"}


def proportion_ci(k: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    """Wilson 得分区间：报告筛选一致率、纳入率等比例时使用。"""
    if n <= 0:
        return (math.nan, math.nan)
    p = k / n
    z = norm_ppf(1 - alpha / 2)
    denom = 1 + z**2 / n
    center = (p + z**2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def heterogeneity_report(res: dict) -> list[str]:
    """把异质性指标转成符合 Cochrane 表述习惯的文字解释。"""
    lines = []
    i2 = res.get("I2", 0.0)
    if not np.isfinite(i2):
        return ["异质性无法估计"]
    if i2 < 30:
        level = "可能不重要"
    elif i2 < 50:
        level = "中等"
    elif i2 < 75:
        level = "较大"
    else:
        level = "很大"
    lines.append(f"I² = {i2 * 100:.1f}%（{level}异质性），τ² = {res.get('tau2', 0):.4f}")
    if np.isfinite(res.get("p_Q", math.nan)):
        sig = "存在" if res["p_Q"] < 0.10 else "未检出"
        lines.append(f"Q 检验 P = {res['p_Q']:.4f}，{sig}统计学显著异质性（Cochrane 以 P<0.10 为界）")
    if np.isfinite(res.get("pi_low", math.nan)) and np.isfinite(res.get("pi_high", math.nan)):
        lines.append(
            f"95% 预测区间 ({res['pi_low']:.3f}, {res['pi_high']:.3f})："
            "未来同类研究的真实效应预计落在该范围内"
        )
    return lines