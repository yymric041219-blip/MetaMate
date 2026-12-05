"""MetaMate —— 系统评价与 Meta 分析工作台。

v2.0 相对 v1 的方法学升级（对应改造依据见文档末尾"方法学依据"）
---------------------------------------------------------------
1. 支持 10 类证据合成形式：干预性二分类 / 连续型 / 单组率 / 相关系数 /
   生存 HR / 剂量反应 / 诊断准确性（双变量模型）/ 基因关联 / 网状（间接比较）/
   伞状综述，不再是"只认 TE+seTE 的通用逆方差合并"。
2. 统计层补齐方法学必备件：6 种 τ² 估计器、HKSJ 校正 + Röver 调整、
   预测区间、留一法、累积分析、亚组 + Q_between、Meta 回归、
   Egger / Begg / Harbord / trim-and-fill / PET-PEESE / 失安全数。
3. 偏倚风险与证据分级：RoB 2、ROBINS-I、NOS、QUADAS-2、AMSTAR 2、
   GRADE 自动建议（人工可改）。
4. 报告合规：PRISMA 2020 流程图、PRISMA-S 检索留痕、PRISMA 条目自检、
   PRISMA 2020 for Abstracts 摘要模板。
5. AI 只做"预筛 + 线索"，双人筛选一致性（κ）可量化，数字一律不交给模型生成。
6. 全流程可导出：Excel 多表、HTML 报告、SVG 矢量图、R 脚本（含多模型对照）。

使用方法：streamlit run app.py
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import math
import os
import re

import numpy as np
import pandas as pd
import streamlit as st

from metamate import (aiassist, effects, figures, fulltext, fulltext_search,
                      importers, persistence, quality, searching, stats,
                      workspace)
from metamate import xlsx as xlsx_io

# ================= 页面配置 =================
st.set_page_config(
    page_title="MetaMate · 系统评价与 Meta 分析工作台",
    page_icon="🧪",
    layout="wide",
    initial_sidebar_state="expanded",
)

# 所有落盘产物写入「本会话专属目录」，多用户并行时互不覆盖
if "workspace_id" not in st.session_state:
    st.session_state.workspace_id = workspace.new_workspace_id()
    try:
        workspace.purge_stale()   # 只清理明显过期的目录，不动活跃会话
    except Exception:
        pass
WS_ID = st.session_state.workspace_id
DATA_DIR = workspace.workspace_dir(WS_ID)

AI_BASE_URL = os.getenv("METAMATE_AI_BASE_URL", "https://api.deepseek.com")
AI_MODEL = os.getenv("METAMATE_AI_MODEL", "deepseek-chat")

# ================= Session State =================
DEFAULTS = {
    "project": {
        "name": "", "pico": "", "inclusion": "", "exclusion": "",
        "databases": ["PubMed"], "search_date": "", "search_query": "",
        "registration": "", "funding": "", "coi": "", "rob_tool": "",
        "screening_method": "", "double_extraction": "", "review_type": "干预性系统评价",
        "framework": "PICO",
    },
    "papers": [], "screened": [], "archived": [], "logs": [], "strategies": [],
    "dedup_stats": {}, "meta_data": None, "ai_results": {}, "dta_data": None,
    "import_reports": [],
}
for _k, _v in DEFAULTS.items():
    if _k not in st.session_state:
        st.session_state[_k] = _v


# ================= 通用工具 =================
def add_log(action: str, detail: str = "") -> None:
    st.session_state.logs.append({
        "时间": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "操作": action, "详情": detail,
    })


def decision_css(v: str) -> str:
    v = str(v)
    if "纳入" in v:
        return "background-color:#d4edda;color:#155724;font-weight:600;"
    if "排除" in v:
        return "background-color:#f8d7da;color:#721c3f;font-weight:600;"
    if ("判断" in v) or ("质疑" in v) or ("待定" in v):
        return "background-color:#fff3cd;color:#856404;font-weight:600;"
    return "background-color:#f1f3f5;color:#495057;"


def decision_label(v: str) -> str:
    v = str(v)
    if "纳入" in v:
        return "🟢 纳入"
    if "排除" in v:
        return "🔴 排除"
    if ("判断" in v) or ("质疑" in v) or ("待定" in v):
        return "🟡 质疑"
    return "⚪ 未判定"


def decision_badge(v: str) -> str:
    return (f'<span style="{decision_css(v)}padding:2px 12px;border-radius:12px;'
            f'display:inline-block;font-size:0.9rem;">{decision_label(v)}</span>')


def fmt(x, nd: int = 3) -> str:
    try:
        if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
            return "—"
        return f"{float(x):.{nd}f}"
    except Exception:
        return str(x)


def _norm_doi_key(doi) -> str:
    """DOI 归一化，用于把全文与题录对齐。"""
    s = str(doi or "").strip().lower()
    s = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", s)
    return s.strip().rstrip(".")


# ================= 全局样式 =================
# 统一视觉：收敛配色、间距与层级，减少 emoji 与边框造成的杂乱
st.markdown("""
<style>
:root {
  --mm-ink:#16202b; --mm-ink2:#42536a; --mm-muted:#8494a6;
  --mm-line:#e4e9f0; --mm-accent:#1a6fd4; --mm-soft:#f5f8fc;
}
/* 收紧默认留白，让内容更紧凑 */
.block-container { padding-top: 2.2rem; padding-bottom: 3rem; max-width: 1280px; }
h1 { font-size: 1.72rem !important; letter-spacing: -.01em; }
h2 { font-size: 1.28rem !important; font-weight: 650 !important; letter-spacing: -.005em; }
h3 { font-size: 1.02rem !important; font-weight: 620 !important; color: var(--mm-ink2); }
/* 侧边栏更安静 */
section[data-testid="stSidebar"] { background: #fbfcfe; border-right: 1px solid var(--mm-line); }
section[data-testid="stSidebar"] .block-container { padding-top: 1.2rem; }
section[data-testid="stSidebar"] h3 {
  font-size: .82rem !important; letter-spacing: .04em; color: var(--mm-muted);
  text-transform: none; margin: .2rem 0 .4rem;
}
/* 按钮更轻 */
.stButton > button { border-radius: 8px; font-weight: 550; }
/* 指标卡 */
div[data-testid="stMetricValue"] { font-size: 1.42rem !important; font-weight: 660; }
div[data-testid="stMetricLabel"] { font-size: .78rem !important; color: var(--mm-muted); }
/* 分隔线更淡 */
hr { margin: 1.1rem 0 !important; border-color: var(--mm-line) !important; }
/* 提示框收窄 */
div[data-testid="stAlert"] { border-radius: 8px; padding: .7rem .9rem; }
</style>
""", unsafe_allow_html=True)


# ================= 侧边栏 =================
# 只放全局配置；项目级设置收进折叠区，避免一屏塞满控件
with st.sidebar:
    st.markdown(
        "<div style='display:flex;align-items:baseline;gap:8px;margin-bottom:2px'>"
        "<span style='font-size:1.24rem;font-weight:700;color:#16202b'>MetaMate</span>"
        "<span style='font-size:.72rem;color:#8494a6'>系统评价工作台</span></div>",
        unsafe_allow_html=True)

    # ---- 连接配置（最常用，默认展开）----
    with st.expander("连接配置", expanded=True):
        st.session_state.setdefault("_api_key", "")
        st.session_state.setdefault("_ai_model", AI_MODEL)
        st.session_state.setdefault("_ai_base", AI_BASE_URL)
        st.session_state.setdefault("_ncbi_key", os.getenv("NCBI_API_KEY", ""))
        st.session_state.setdefault("_entrez_email", os.getenv("ENTREZ_EMAIL", ""))

        st.text_input("AI API Key", type="password", key="_api_key",
                      help="用于 AI 拆题与预筛。不填也能完成全部统计与报告")
        with st.expander("模型与检索参数", expanded=False):
            st.text_input("模型名", key="_ai_model")
            st.text_input("API Base URL", key="_ai_base")
            st.text_input("NCBI API Key（可选）", type="password", key="_ncbi_key")
            st.text_input("联系邮箱（NCBI / Unpaywall 要求）", key="_entrez_email")

    # 统一从会话状态取值：折叠不影响
    api_key = st.session_state.get("_api_key", "")
    ai_model = st.session_state.get("_ai_model", AI_MODEL)
    ai_base = st.session_state.get("_ai_base", AI_BASE_URL)
    ncbi_key = st.session_state.get("_ncbi_key", "")
    entrez_email = st.session_state.get("_entrez_email", "")

    # ---- AI 拆题 ----
    with st.expander("AI 拆题", expanded=False):
        review_type = st.selectbox("系统评价类型", [
            "干预性系统评价", "观察性（暴露-结局）", "诊断准确性", "预后/预测模型",
            "患病率/单组率", "剂量反应", "网状 Meta 分析", "伞状综述（Overview）",
            "质性证据综合", "动物实验（SYRCLE）",
        ], index=0)
        framework = st.selectbox("问题框架", list(aiassist.FRAMEWORKS.keys()), index=0)
        topic = st.text_input("研究题目", placeholder="他汀对老年人心血管事件的预防")
        if st.button("拆解题目", type="primary", width="stretch", key="split_topic_btn"):
            if not api_key:
                st.warning("需要 AI API Key")
            elif not topic.strip():
                st.warning("请输入研究题目")
            else:
                with st.spinner("拆解中…"):
                    r = aiassist.split_topic(api_key, topic, framework=framework,
                                             review_type=review_type,
                                             model=ai_model, base_url=ai_base)
                if r:
                    pj = st.session_state.project
                    pj["name"] = topic
                    pj["review_type"] = review_type
                    pj["framework"] = framework
                    pj["pico"] = "\n".join(
                        f"{k}: {r.get(k, '')}" for k in ("P", "I", "C", "O", "S") if r.get(k))
                    inc, exc = r.get("inclusion", []), r.get("exclusion", [])
                    pj["inclusion"] = "\n".join(inc) if isinstance(inc, list) else str(inc)
                    pj["exclusion"] = "\n".join(exc) if isinstance(exc, list) else str(exc)
                    pj["search_query"] = r.get("pubmed_query", "")
                    pj["embase_query"] = r.get("embase_query", "")
                    pj["mesh_terms"] = r.get("mesh_terms", [])
                    pj["search_caveats"] = r.get("search_caveats", "")
                    pj["protocol_notes"] = r.get("protocol_notes", "")
                    add_log("AI 拆题", f"{topic[:40]}（{review_type}）")
                    st.toast("已填入项目设置")
                    st.rerun()
                else:
                    st.error("拆解失败，请检查 Key 与模型名")

    # ---- 项目设置（折叠：内容多但不常改）----
    pj = st.session_state.project
    with st.expander("项目设置", expanded=not bool(pj.get("name"))):
        pj["name"] = st.text_input("项目名称", value=pj.get("name") or "新建 Meta 分析项目")
        pj["pico"] = st.text_area("PICO / 研究问题", value=pj.get("pico", ""), height=88)
        pj["inclusion"] = st.text_area("纳入标准", value=pj.get("inclusion", ""), height=76)
        pj["exclusion"] = st.text_area("排除标准", value=pj.get("exclusion", ""), height=76)

    with st.expander("注册与合规（PRISMA 24–26）", expanded=False):
        pj["registration"] = st.text_input("注册号（PROSPERO 等）",
                                           value=pj.get("registration", ""))
        _tools = ["", "RoB 2", "ROBINS-I", "NOS", "QUADAS-2", "SYRCLE", "AMSTAR 2"]
        pj["rob_tool"] = st.selectbox(
            "偏倚风险工具", _tools,
            index=_tools.index(pj["rob_tool"]) if pj.get("rob_tool") in _tools else 0)
        pj["screening_method"] = st.text_input("筛选方式说明",
                                               value=pj.get("screening_method", ""),
                                               placeholder="AI 预筛 + 双人独立复核")
        pj["double_extraction"] = st.text_input("数据提取方式",
                                                value=pj.get("double_extraction", ""))
        pj["funding"] = st.text_input("资金来源", value=pj.get("funding", ""))
        pj["coi"] = st.text_input("利益冲突声明", value=pj.get("coi", ""))

    # ---- 状态（一行紧凑显示）----
    _n1 = len(st.session_state.papers)
    _n2 = len(st.session_state.screened)
    st.markdown(
        f"<div style='display:flex;gap:14px;font-size:.78rem;color:#8494a6;"
        f"border-top:1px solid #e4e9f0;padding-top:10px;margin-top:4px'>"
        f"<span>检索 <b style='color:#16202b'>{_n1}</b></span>"
        f"<span>待筛 <b style='color:#16202b'>{_n2}</b></span>"
        f"<span>全文 <b style='color:#16202b'>{len(st.session_state.get('_fulltext') or {})}</b></span>"
        f"</div>", unsafe_allow_html=True)
    st.caption("AI 输出仅作线索，纳入排除与统计解释须人工确认。")


# ================= 主界面 =================
# 步骤导航：一次只渲染当前步骤，减少认知负担，也避免一次执行所有页签拖慢响应
STEPS = [
    ("检索与去重", "获取文献"),
    ("外部文献导入", "题录 + 全文"),
    ("文献筛选", "题录筛选"),
    ("数据与效应量", "录入数据"),
    ("统计合成", "合并分析"),
    ("偏倚与 GRADE", "质量评价"),
    ("报告与存档", "成文交付"),
    ("方法学参考", "辅助资料"),
]

# 当前步骤（必须在 STEPS 定义之后才能做边界检查）
st.session_state.setdefault("step_idx", 0)
STEP = int(st.session_state.step_idx)
if not (0 <= STEP < len(STEPS)):
    STEP = 0
    st.session_state.step_idx = 0


def _step_done(i: int) -> bool:
    """判断某步骤是否已完成，用于导航打勾与进度条。"""
    ss = st.session_state
    if i == 0:
        return bool(ss.get("papers"))
    if i == 1:
        # 导入步骤：题录导入或全文获取任一完成即算完成
        return bool(ss.get("import_reports") or ss.get("_fulltext")
                    or ss.get("_ft_search"))
    if i == 2:
        return any(p.get("final_decision") for p in (ss.get("screened") or []))
    if i == 3:
        return ss.get("meta_data") is not None or ss.get("dta_data") is not None
    if i == 4:
        return bool(ss.get("_res")) or bool(ss.get("_dta_result"))
    if i == 5:
        return bool(ss.get("_grade")) or bool(ss.get("_rob_summary"))
    if i == 6:
        return bool(ss.get("_report_html"))
    return False


def _goto(i: int) -> None:
    st.session_state.step_idx = max(0, min(len(STEPS) - 1, i))
    st.rerun()


def _quick_save(slot: int) -> None:
    """一键把当前进度存成项目码，供用户复制留存。

    只做一件事：生成项目码并显示出来。不写服务器、不发网络请求，
    因此对额度零消耗（纯本地 JSON 压缩）。
    """
    state = {
        "project": st.session_state.project,
        "papers": st.session_state.papers,
        "screened": st.session_state.screened,
        "archived": st.session_state.archived,
        "logs": st.session_state.logs,
        "strategies": st.session_state.strategies,
        "dedup_stats": st.session_state.dedup_stats,
        "meta_data": st.session_state.meta_data,
        "dta_data": st.session_state.dta_data,
    }
    snap = persistence.build_snapshot(state)
    slim, notes = persistence.shrink_for_storage(snap)
    st.session_state[f"_quick_code_{slot}"] = persistence.encode_project_code(slim)
    st.session_state[f"_quick_desc_{slot}"] = persistence.describe_snapshot(slim)
    st.session_state[f"_quick_notes_{slot}"] = notes


def _next_hint(cur: int, text: str, target: int | None = None) -> None:
    """每个步骤末尾：下一步出口 + 保存当前进度。"""
    st.markdown("---")
    c1, c2, c3 = st.columns([3.4, 1, 1])
    with c1:
        st.caption("下一步：" + text)
    with c2:
        if st.button("保存进度", key=f"save_{cur}", width="stretch",
                     help="生成一段项目码，复制保存即可，之后随时粘回来恢复"):
            _quick_save(cur)
    with c3:
        tgt = cur + 1 if target is None else target
        if 0 <= tgt < len(STEPS):
            if st.button("继续 →", key=f"next_{cur}", width="stretch"):
                _goto(tgt)

    # 保存后展示项目码（折叠，不占版面）
    _code = st.session_state.get(f"_quick_code_{cur}")
    if _code:
        with st.expander("进度已保存 —— 点开复制这段码", expanded=True):
            st.caption(st.session_state.get(f"_quick_desc_{cur}", ""))
            st.code(_code, language=None)
            st.caption("完整复制（含开头 MM1-）。下次在任意设备打开本页，"
                       "粘贴到顶部「接着上次做？」即可恢复。")
            for _n in st.session_state.get(f"_quick_notes_{cur}", []):
                st.caption("· " + _n)


# 项目标题 + 全局进度
_hdr1, _hdr2 = st.columns([3, 2])
with _hdr1:
    st.title(st.session_state.project.get("name") or "新建 Meta 分析项目")
with _hdr2:
    _done_n = sum(1 for _i in range(len(STEPS)) if _step_done(_i))
    st.markdown(
        f"<div style='text-align:right;padding-top:16px;color:#6b7280;font-size:13px'>"
        f"项目进度　<b style='color:#2563eb;font-size:20px'>{_done_n}</b>/{len(STEPS)} 步</div>",
        unsafe_allow_html=True)
    st.progress(_done_n / max(len(STEPS), 1))

# 顶部导航：带名称的可点击步骤条（点一下即进入该步）
st.markdown("""
<style>
/* 步骤导航：radio 渲染成横向胶囊，保留完整名称 */
div[data-testid="stRadio"] > label { display: none; }
div[data-testid="stRadio"] > div[role="radiogroup"] {
  display: flex; gap: 4px; flex-wrap: nowrap; overflow-x: auto;
  padding-bottom: 2px;
}
div[data-testid="stRadio"] > div[role="radiogroup"] > label {
  flex: 1 1 0; min-width: 78px;
  background: #f4f7fa; border: 1px solid #e4e9f0; border-radius: 9px;
  padding: 7px 6px 6px; text-align: center; cursor: pointer;
  transition: background .12s, border-color .12s, transform .08s;
}
div[data-testid="stRadio"] > div[role="radiogroup"] > label:hover {
  background: #eaf2fd; border-color: #bcd6f5;
}
div[data-testid="stRadio"] > div[role="radiogroup"] > label:active { transform: scale(.97); }
/* 隐藏原生圆点 */
div[data-testid="stRadio"] > div[role="radiogroup"] > label > div:first-child { display: none; }
div[data-testid="stRadio"] > div[role="radiogroup"] > label p {
  font-size: 12px; font-weight: 600; color: #42536a; margin: 0; line-height: 1.35;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
/* 当前步骤高亮 */
div[data-testid="stRadio"] > div[role="radiogroup"] > label:has(input:checked) {
  background: #1a6fd4; border-color: #1a6fd4; box-shadow: 0 1px 5px rgba(26,111,212,.28);
}
div[data-testid="stRadio"] > div[role="radiogroup"] > label:has(input:checked) p { color: #fff; }
/* 当前步骤大字标题 */
.mm-cur{display:flex;align-items:baseline;gap:9px;margin:10px 0 0}
.mm-cur .idx{font-size:11.5px;font-weight:700;color:#1a6fd4;letter-spacing:.05em}
.mm-cur .nm{font-size:21px;font-weight:700;color:#16202b;letter-spacing:-.01em}
.mm-cur .grp{font-size:11.5px;color:#8494a6;background:#f2f6fb;border-radius:9px;padding:2px 8px}
</style>
""", unsafe_allow_html=True)

# 步骤选项：编号 + 名称（已完成的加 ✓）
_step_labels = []
for _i, (_nm, _g) in enumerate(STEPS):
    _mark = "✓" if (_step_done(_i) and _i != STEP) else str(_i + 1)
    _step_labels.append(f"{_mark} {_nm}")

# 用 radio 实现"点一下即进入"。关键优化：改用 on_change 回调，
# 让点击时立即更新 step_idx，本次重跑直接渲染新步骤，省掉一次全量渲染。
_step_labels = []
for _i, (_nm, _g) in enumerate(STEPS):
    _mark = "✓" if (_step_done(_i) and _i != STEP) else str(_i + 1)
    _step_labels.append(f"{_mark} {_nm}")


def _on_step_pick():
    """用户点击步骤条时的回调：直接改索引，无需再 rerun。"""
    picked = st.session_state.get("step_radio")
    try:
        st.session_state.step_idx = _step_labels.index(picked)
    except (ValueError, AttributeError):
        pass


def _goto_step(target: int):
    """上一步/下一步的回调：同时同步 radio 的值，保证两者不打架。"""
    target = max(0, min(len(STEPS) - 1, target))
    st.session_state.step_idx = target
    try:
        st.session_state.step_radio = _step_labels[target]
    except IndexError:
        pass


# 保证 radio 的当前值与 step_idx 一致（步骤完成状态变化会让 label 的 ✓ 改变）
if st.session_state.get("step_radio") not in _step_labels:
    st.session_state.step_radio = _step_labels[STEP]

st.radio("步骤", _step_labels, horizontal=True, label_visibility="collapsed",
         key="step_radio", on_change=_on_step_pick)

# 当前步骤标题
_nm_cur, _grp_cur = STEPS[STEP]
st.markdown(
    f"<div class='mm-cur'><span class='idx'>第 {STEP + 1} / {len(STEPS)} 步</span>"
    f"<span class='nm'>{_nm_cur}</span>"
    f"<span class='grp'>{_grp_cur}</span></div>", unsafe_allow_html=True)

# 上一步 / 下一步：用 on_click 回调，点击即生效，不再 st.rerun()
_nav = st.columns([1, 1])
with _nav[0]:
    st.button("← 上一步", disabled=(STEP == 0), width="stretch", key="prev_step",
              on_click=_goto_step, args=(STEP - 1,))
with _nav[1]:
    st.button("下一步 →", disabled=(STEP == len(STEPS) - 1), width="stretch",
              key="next_step", on_click=_goto_step, args=(STEP + 1,))


# ---- 新会话的恢复入口：避免"一退出就得从头再来" ----
# 判断是否为"空项目"：没有任何数据且用户还没开始操作
_is_empty = (not st.session_state.get("papers")
             and not st.session_state.get("screened")
             and st.session_state.get("meta_data") is None
             and not st.session_state.get("_restore_dismissed"))

if _is_empty:
    with st.container():
        st.info(
            "**接着上次做？** 进度不会自动保留（会话结束即释放）。"
            "若你之前保存过「项目码」，粘贴到下面即可恢复；"
            "没有的话可以从第 1 步开始。",
            icon="💾")
        rc1, rc2 = st.columns([3, 1])
        with rc1:
            _resume_code = st.text_input(
                "粘贴项目码", placeholder="MM1-…（在「⑧ 报告与存档」生成）",
                label_visibility="collapsed", key="resume_code_input")
        with rc2:
            if st.button("恢复进度", width="stretch", key="resume_btn"):
                if not _resume_code.strip():
                    st.warning("请先粘贴项目码")
                else:
                    _dec = persistence.decode_project_code(_resume_code)
                    if not _dec["ok"]:
                        st.error(_dec["error"])
                    else:
                        for k, v in persistence.snapshot_to_state(_dec["snapshot"]).items():
                            st.session_state[k] = v
                        add_log("恢复进度",
                                _dec["snapshot"].get("saved_at", ""))
                        st.success("已恢复：" +
                                   persistence.describe_snapshot(_dec["snapshot"]))
                        st.rerun()
        if st.button("先不用，从空白开始", key="dismiss_restore"):
            st.session_state["_restore_dismissed"] = True
            st.rerun()


# 进度回调：只用函数内局部变量，不设模块级可变全局（多用户并行时全局会被串写）


def _build_html_report(project, res, analyses, grade, counts, figmod, logs) -> str:
    """生成自包含 HTML 报告（图表内嵌为 SVG）。"""
    title = project.get("name") or "Meta 分析报告"
    date = datetime.date.today().isoformat()
    flow = figmod.prisma_flow_svg(counts)
    funnel = ""
    methods = figmod.methods_paragraph(project, res, analyses)
    grade_html = figmod.grade_sentence(grade) if grade else ""
    logs_df = pd.DataFrame(logs) if logs else pd.DataFrame()

    def df_html(d) -> str:
        if d is None or len(d) == 0:
            return "<p class='muted'>（无）</p>"
        return d.to_html(index=False, classes="tbl", border=0, escape=True)

    prisma_rows = "".join(
        f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in counts.items()
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{title}</title>
<style>
:root{{--ink:#1f2937;--muted:#6b7280;--line:#e5e7eb;--accent:#2563eb}}
*{{box-sizing:border-box}}
body{{margin:0;padding:48px 32px;font-family:"Microsoft YaHei","PingFang SC",sans-serif;
color:var(--ink);line-height:1.75;background:#fff}}
.wrap{{max-width:900px;margin:0 auto}}
h1{{font-size:26px;border-bottom:3px solid var(--accent);padding-bottom:12px;margin-bottom:6px}}
h2{{font-size:19px;margin-top:36px;padding-left:10px;border-left:4px solid var(--accent)}}
h3{{font-size:15px;color:#374151;margin-top:22px}}
.meta{{color:var(--muted);font-size:13px;margin-bottom:28px}}
table.tbl{{border-collapse:collapse;width:100%;font-size:13px;margin:12px 0}}
table.tbl th{{background:#f1f5f9;text-align:left;padding:8px 10px;border:1px solid var(--line);font-weight:600}}
table.tbl td{{padding:7px 10px;border:1px solid var(--line);vertical-align:top}}
.muted{{color:var(--muted);font-size:13px}}
.kpi{{display:flex;gap:14px;flex-wrap:wrap;margin:16px 0}}
.kpi div{{flex:1;min-width:140px;border:1px solid var(--line);border-radius:8px;padding:12px 14px;background:#fafbfc}}
.kpi b{{display:block;font-size:20px;margin-top:4px}}
.figure{{border:1px solid var(--line);border-radius:8px;padding:10px;margin:16px 0;overflow:auto;background:#fcfcfd}}
footer{{margin-top:48px;padding-top:16px;border-top:1px solid var(--line);
color:var(--muted);font-size:12px}}
@media print{{body{{padding:0}} .figure{{break-inside:avoid}}}}
</style></head><body><div class="wrap">
<h1>{title}</h1>
<div class="meta">生成日期：{date} ｜ 由 MetaMate 自动生成 ｜ 遵循 PRISMA 2020 报告规范</div>

<h2>1 研究问题与纳排标准</h2>
<h3>PICO</h3><pre style="white-space:pre-wrap;font-family:inherit">{project.get('pico','（未填写）')}</pre>
<h3>纳入标准</h3><pre style="white-space:pre-wrap;font-family:inherit">{project.get('inclusion','（未填写）')}</pre>
<h3>排除标准</h3><pre style="white-space:pre-wrap;font-family:inherit">{project.get('exclusion','（未填写）')}</pre>

<h2>2 文献筛选流程（PRISMA 2020）</h2>
<div class="figure">{flow}</div>
<h3>计数明细</h3>
<table class="tbl"><tr><th>指标</th><th>数值</th></tr>{prisma_rows}</table>

<h2>3 统计方法与结果</h2>
<pre style="white-space:pre-wrap;font-family:inherit;background:#fafbfc;padding:16px;border-radius:8px;border:1px solid var(--line)">{methods}</pre>
<div class="kpi">
<div>合并研究数<b>{res.get('k','—')}</b></div>
<div>I²（异质性）<b>{res.get('I2',0)*100:.1f}%</b></div>
<div>τ²<b>{res.get('tau2',0):.4f}</b></div>
<div>P 值<b>{res.get('p', float('nan')):.4f}</b></div>
</div>

<h2>4 发表偏倚</h2>
{df_html(pd.DataFrame([{k: v for k, v in analyses.get('egger', {}).items() if not isinstance(v, (list, dict))}]) if analyses.get('egger') else None)}

<h2>5 证据确定性（GRADE）</h2>
<p>{grade_html or '（未评估）'}</p>

<h2>6 操作日志（可追溯性）</h2>
{df_html(logs_df)}

<footer>本报告由 MetaMate 生成，统计结果可复现；AI 仅参与文献预筛与文字组织，
所有纳入决策与数值均需人工核对后方可发表。</footer>
</div></body></html>"""


def _load_evidence_library() -> "pd.DataFrame | None":
    """读取站内文献库（带会话级缓存，避免每次重读 CSV）。"""
    import os as _os
    cache_key = "_evidence_lib_df"
    if cache_key in st.session_state:
        return st.session_state[cache_key]
    path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                         "evidence_library.csv")
    if not _os.path.exists(path):
        st.session_state[cache_key] = None
        return None
    try:
        df = pd.read_csv(path)
        df["cited"] = pd.to_numeric(df["cited"], errors="coerce").fillna(0).astype(int)
        st.session_state[cache_key] = df
        return df
    except Exception:
        st.session_state[cache_key] = None
        return None


def _similar_papers(project: dict, topic_hint: str = "", limit: int = 6) -> "pd.DataFrame | None":
    """按项目题目关键词，从文献库找同类高被引研究作参照。"""
    lib = _load_evidence_library()
    if lib is None or not len(lib):
        return None
    text = " ".join([
        str(project.get("name", "")),
        str(project.get("pico", "")),
        str(topic_hint or ""),
    ]).lower()
    if not text.strip():
        return None
    # 抽取有意义的英文关键词
    import re as _re
    stop = {"the", "and", "for", "with", "meta", "analysis", "systematic",
            "review", "study", "studies", "effect", "effects", "among",
            "versus", "patients", "clinical", "trial", "trials", "risk"}
    words = [w for w in _re.findall(r"[a-zA-Z]{4,}", text) if w not in stop]
    if not words:
        return None
    mask = lib["title"].astype(str).str.lower().apply(
        lambda t: any(w in t for w in words[:8]))
    sub = lib[mask].sort_values("cited", ascending=False)
    if not len(sub):
        return None
    return sub.head(limit)


def _interp_result(res: dict, log_scale: bool = False) -> list[tuple[str, list[str]]]:
    """依据方法学文献中的判断标准，把统计结果转成结论判读。

    判断依据：
      - CI 是否跨无效线（统计学意义）
      - 预测区间是否跨无效线（外推可靠性，Riley 等主张常规报告）
      - I² 与 τ² 的量级（Higgins 2002 的解释边界）
      - 研究数（小样本下 CI 偏窄、偏倚检验无效）
      - 是否启用 HKSJ（IntHout 2014）
    返回 [(级别, [说明...]), ...]
    """
    import math as _m
    out: list[tuple[str, list[str]]] = []
    est = res.get("estimate", _m.nan)
    lo, hi = res.get("ci_low", _m.nan), res.get("ci_high", _m.nan)
    k = int(res.get("k") or 0)
    i2 = float(res.get("I2") or 0)
    tau2 = float(res.get("tau2") or 0)
    pi_lo, pi_hi = res.get("pi_low", _m.nan), res.get("pi_high", _m.nan)
    p = res.get("p", _m.nan)
    hksj = bool(res.get("hksj"))

    def _fmt(v):
        if not _m.isfinite(v):
            return "—"
        return f"{_m.exp(v):.3f}" if log_scale else f"{v:.3f}"

    ci_crosses = _m.isfinite(lo) and _m.isfinite(hi) and lo < 0 < hi
    pi_ok = _m.isfinite(pi_lo) and _m.isfinite(pi_hi)
    pi_crosses = pi_ok and pi_lo < 0 < pi_hi

    robust, cautious, weak = [], [], []

    # 1. 合并效应量与置信区间
    if _m.isfinite(est) and not ci_crosses:
        robust.append(
            f"合并效应量为 {_fmt(est)}（95% CI {_fmt(lo)}–{_fmt(hi)}），"
            f"置信区间不跨无效线（P = {p:.4f}），**存在统计学显著的合并效应**。")
    elif _m.isfinite(est):
        weak.append(
            f"合并效应量 {_fmt(est)} 的 95% CI（{_fmt(lo)}–{_fmt(hi)}）**跨越无效线**，"
            "不能断言存在效应；应表述为「未发现显著差异」而非「证明无效」。")

    # 2. 预测区间：决定结论能否外推
    if pi_ok and pi_crosses:
        cautious.append(
            f"95% 预测区间（{_fmt(pi_lo)}–{_fmt(pi_hi)}）**跨过无效线**——"
            "这意味着未来同类研究的真实效应可能方向相反。"
            "结论应限定在当前证据范围，不可外推为普适结论。")
    elif pi_ok and not pi_crosses:
        robust.append(
            f"95% 预测区间（{_fmt(pi_lo)}–{_fmt(pi_hi)}）不跨无效线，"
            "说明结论对「下一个研究」也较可能成立，外推性相对可靠。")

    # 3. 异质性
    if i2 >= 0.75:
        cautious.append(
            f"I² = {i2*100:.0f}% 属很大异质性。此时合并值更像是「平均效应」而非"
            "「共同效应」，必须分析异质性来源（亚组/回归）并在讨论中说明。")
    elif i2 >= 0.5:
        cautious.append(f"I² = {i2*100:.0f}%，存在中等以上异质性，建议做亚组或敏感性分析验证结论。")
    else:
        robust.append(f"I² = {i2*100:.0f}%，异质性较小，合并结果较一致。")

    # 4. 小样本校正
    if k < 5:
        if hksj:
            cautious.append(
                f"仅 {k} 项研究，已启用 HKSJ 校正——这是必要的，"
                "因为小样本下常规随机效应模型的 CI 往往过窄。")
        else:
            weak.append(
                f"仅 {k} 项研究但未启用 HKSJ 校正，置信区间可能被低估，"
                "建议在第 5 步重新分析并勾选「HKSJ 校正」。")

    # 5. 研究数对推断的限制
    if k < 10:
        cautious.append(
            f"研究数 {k} < 10：发表偏倚检验功效不足，"
            "「未检出偏倚」不能作为无偏倚的证据；需在局限性中明确说明。")

    if robust:
        out.append(("稳健", robust))
    if cautious:
        out.append(("需谨慎", cautious))
    if weak:
        out.append(("不足以支持结论", weak))
    return out


def _build_r_script(df, col_te, col_se, col_study, tau_method, model, hksj,
                    measure, log_scale) -> str:
    """生成与当前分析设定完全一致的 R 复现脚本（metafor 主、meta 交叉验证）。"""
    mea_map = {"OR": "OR", "RR": "RR", "RD": "RD", "MD": "MD", "SMD": "SMD",
               "HR": "HR", "ZCOR": "ZCOR", "SLOPE": "GEN", "logit": "PLO",
               "FT": "PFT", "PRAW": "PR", "GEN": "GEN"}
    mea = mea_map.get(str(measure), "GEN")
    method_map = {"DL": "DL", "REML": "REML", "PM": "PM", "HS": "HS", "SJ": "SJ", "HE": "EB"}
    r_method = method_map.get(str(tau_method), "DL")
    sm_line = "" if mea == "GEN" else f', sm = "{mea}"'
    test_arg = "knha" if hksj else "z"
    refline = 0
    return f'''# MetaMate 自动生成 —— 与界面设置一一对应
# 依赖：install.packages("metafor")   # 交叉验证还需 "meta"
library(metafor)

dat <- read.csv("{DATA_DIR}/meta_data.csv", header = TRUE)
dat$yi    <- dat${col_te}
dat$sei   <- dat${col_se}
dat$study <- dat${col_study}
dat <- dat[is.finite(dat$yi) & is.finite(dat$sei) & dat$sei > 0, ]

# ---- 主分析：{tau_method} 估计器，{test_arg} 检验 ----
res <- rma(yi = yi, sei = sei, data = dat,
           method = "{r_method}", test = "{test_arg}")
print(res)
print(confint(res))          # τ² 与 I² 的置信区间

# ---- 森林图（含预测区间）----
pdf("forest_plot.pdf", width = 10, height = max(5, 1.4 + 0.35 * nrow(dat)))
forest(res, slab = dat$study, header = c("研究", "效应量 [95% CI]"),
       xlab = "效应量", addpred = TRUE, refline = {refline})
dev.off()

# ---- 发表偏倚（研究数 ≥10 才有意义）----
if (nrow(dat) >= 10) {{
  pdf("funnel_plot.pdf", width = 7, height = 6); funnel(res); dev.off()
  print(regtest(res, model = "lm"))     # Egger 检验
  print(ranktest(res))                  # Begg 秩相关
  print(trimfill(res))                  # trim-and-fill 校正
}}

# ---- 敏感性分析 ----
print(leave1out(res))                   # 留一法
if (nrow(dat) >= 4) print(cumul(res))   # 累积 Meta 分析

# ---- 亚组与 Meta 回归（按需取消注释，替换变量名）----
# res_sub <- rma(yi, sei, mods = ~ subgroup, data = dat, method = "{r_method}")
# print(res_sub)
# res_reg <- rma(yi, sei, mods = ~ year, data = dat, method = "{r_method}")
# print(res_reg)

# ---- 用 meta 包交叉验证 ----
# library(meta)
# m <- metagen(TE = yi, seTE = sei, studlab = study, data = dat{sm_line},
#              method.tau = "{r_method}", hakn = {str(hksj).upper()},
#              prediction = TRUE)
# print(m); forest(m)
'''


# =============================================================================
# ① 检索与去重
# =============================================================================
if STEP == 0:
    st.header("检索策略与去重")
    st.caption("从 PubMed 检索文献，系统自动去重并记录检索式。")
    with st.expander("这一步的方法学要点", expanded=False):
        st.markdown("""
**检索式写法**：布尔运算符必须大写（`AND` / `OR` / `NOT`），PubMed 不识别小写。
字段标签如 `[tiab]`（题名摘要）、`[MeSH]`（主题词）能显著提高查准率。

**建议**：先做预检索确认命中量级，再定最终检索式；检索式与日期会自动留痕，可直接写入论文方法部分。
        """)


    col_a, col_b = st.columns([3, 2])
    with col_a:
        query = st.text_area("PubMed 检索式", value=st.session_state.project.get("search_query", ""),
                             height=110,
                             help="支持 MeSH 与字段标签，如 (\"statins\"[tiab] OR \"hydroxymethylglutaryl-CoA reductase inhibitors\"[MeSH])")
        if st.session_state.project.get("embase_query"):
            st.caption("AI 给出的 Embase/Web of Science 版检索式：")
            st.code(st.session_state.project["embase_query"], language="text")
    with col_b:
        max_results = st.slider("最大获取条数", 50, 3000, 300, step=50)
        d1, d2 = st.columns(2)
        date_from = d1.text_input("起始日期（YYYY 或 YYYY/MM/DD）", "")
        date_to = d2.text_input("截止日期", "")
        pub_types = st.multiselect("出版类型限定（可留空）", [
            "Randomized Controlled Trial", "Clinical Trial", "Meta-Analysis",
            "Systematic Review", "Observational Study", "Review",
        ], default=[])
        languages = st.multiselect("语种限定", ["eng", "chi", "jpn", "ger", "fre"], default=[])

    # 检索式结构检查
    chk = searching.validate_pubmed_query(query)
    if query.strip():
        if chk["issues"]:
            for msg in chk["issues"]:
                st.error(f"检索式问题：{msg}")
        if chk["warnings"]:
            with st.expander(f"检索式提示（{len(chk['warnings'])} 条）", expanded=False):
                for msg in chk["warnings"]:
                    st.warning(msg)
        if chk["ok"] and not chk["warnings"]:
            st.success("检索式结构检查通过")

    b1, b2, b3 = st.columns(3)
    run_pubmed = b1.button("检索 PubMed", type="primary", width="stretch")
    run_epmc = b2.button("补充检索 Europe PMC", width="stretch")
    clear_all = b3.button("清空检索结果", width="stretch")

    if clear_all:
        st.session_state.papers = []
        st.session_state.screened = []
        st.session_state.strategies = []
        st.session_state.dedup_stats = {}
        add_log("清空检索结果", "")
        st.rerun()

    if run_pubmed:
        if not query.strip():
            st.warning("请先填写检索式")
        else:
            bar = st.progress(0.0)
            txt = st.empty()

            def cb(frac, text):
                bar.progress(min(1.0, max(0.0, frac)))
                txt.text(text)

            out = searching.search_pubmed(
                query, max_results=max_results, api_key=ncbi_key, email=entrez_email,
                date_from=date_from, date_to=date_to,
                pub_types=pub_types, languages=languages, progress=cb)
            bar.empty()
            txt.empty()
            if out["ok"]:
                merged = st.session_state.papers + out["records"]
                uni, dst = searching.deduplicate(merged)
                st.session_state.papers = merged
                st.session_state.screened = uni
                st.session_state.dedup_stats = dst
                st.session_state.strategies.append(out["strategy"])
                st.session_state.project["search_query"] = query
                st.session_state.project["search_date"] = datetime.date.today().isoformat()
                add_log("PubMed 检索",
                        f"命中 {out['total_available']}，获取 {out['fetched']}，去重后 {len(uni)}")
                st.success(f"检索完成：数据库命中 {out['total_available']} 条，"
                           f"获取 {out['fetched']} 条，去重后 {len(uni)} 条")
            else:
                st.error(out.get("error", "检索失败"))

    if run_epmc:
        if not query.strip():
            st.warning("请先填写检索式")
        else:
            with st.spinner("正在检索 Europe PMC…"):
                out = searching.search_europepmc(query, max_results=max_results)
            if out["ok"]:
                merged = st.session_state.papers + out["records"]
                uni, dst = searching.deduplicate(merged)
                st.session_state.papers = merged
                st.session_state.screened = uni
                st.session_state.dedup_stats = dst
                st.session_state.strategies.append(out["strategy"])
                add_log("Europe PMC 检索", f"获取 {out['fetched']}，去重后 {len(uni)}")
                st.success(f"Europe PMC 获取 {out['fetched']} 条，合并去重后共 {len(uni)} 条")
            else:
                st.error(out.get("error", "Europe PMC 检索失败"))

    # ---- 结果展示 ----
    if st.session_state.papers:
        dst = st.session_state.dedup_stats or {}
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("原始记录", dst.get("input", len(st.session_state.papers)))
        m2.metric("去重剔除", dst.get("removed", 0))
        m3.metric("去重后", dst.get("output", len(st.session_state.screened)))
        m4.metric("数据库数", len(st.session_state.strategies))

        with st.expander("去重明细（PRISMA-S 要求可复现）", expanded=False):
            st.write(f"按 DOI 剔除 {dst.get('by_doi',0)} 条；"
                     f"按题名剔除 {dst.get('by_title',0)} 条；"
                     f"按作者-年份-期刊剔除 {dst.get('by_meta',0)} 条")
            st.caption("去重规则：DOI 归一化 → 题名标准化（去标点/变音符/HTML 标签）→ "
                       "短题名补充「首作者+年份+期刊」比对")

        show_cols = [c for c in ("pmid", "title", "first_author", "journal", "year",
                                 "pub_types", "doi", "source_db")
                     if c in pd.DataFrame(st.session_state.papers).columns]
        st.dataframe(pd.DataFrame(st.session_state.papers)[show_cols],
                     width="stretch", height=320, hide_index=True)

        if st.session_state.strategies:
            st.markdown(searching.prisma_s_record(st.session_state.strategies, dst))

        flat = pd.DataFrame(st.session_state.papers)
        st.download_button("下载检索结果（Excel）",
                           xlsx_io.dataframe_to_xlsx(flat, "检索结果"),
                           file_name="检索结果.xlsx", mime=xlsx_io.XLSX_MIME)

    else:
        st.info("尚未检索。填写检索式后点击「检索 PubMed」，"
                "或先在侧边栏用 AI 拆题自动生成检索式。")

    _next_hint(0, "检索结果会自动去重并进入筛选池；其他数据库的文献可在「外部文献导入」补充。", 1)


# =============================================================================
# ② 外部文献导入
# =============================================================================
if STEP == 1:
    st.header("外部文献导入：题录 + 全文")
    st.caption("导入其他数据库的题录文件，以及你下载的 PDF / CAJ 全文。")
    with st.expander("这一步的方法学要点", expanded=False):
        st.markdown("""
**中文库优先用 RefWorks 格式**：知网表格导出默认不含摘要，AI 只能凭题名判断，
准确率明显下降。RefWorks 格式带摘要，是首选。

**去重规则**：DOI 归一化 → 题名标准化（去标点/HTML标签/变音符）→ 相似度 ≥0.92。
三条规则分别统计剔除数，可在去重明细中核对。
        """)


    st.markdown(
        "**一个入口导入全部材料**：其他数据库的题录文件、已下载的 **PDF / CAJ 全文**、"
        "或直接让程序自动搜寻开放获取全文。文件类型自动识别，无需手动选择。"
    )

    imp_tabs = st.tabs(["📄 题录文件（RIS/RefWorks/BibTeX…）",
                        "📎 全文 PDF / CAJ",
                        "🔍 自主搜寻全文"])

    # ================= 页签 1：题录文件 =================
    with imp_tabs[0]:
        st.caption(
            "支持知网 / 万方 / 维普的 RefWorks、RIS（EndNote、WoS、Embase、Cochrane）、"
            "PubMed NBIB、BibTeX、CSL-JSON（Zotero）以及知网表格。")
        with st.expander("各数据库怎么导出（按此操作可带摘要）", expanded=False):
            st.markdown("""
**知网 CNKI**：勾选文献 → 导出与分析 → 导出文献 → 选 **RefWorks** → 导出 → 复制全部文本，
或保存为 `.txt` 上传。
> 知网表格导出默认**不含摘要**，AI 只能凭题名判断；要发挥 AI 筛选能力，请务必用 RefWorks 格式。

**万方 / 维普**：导出 → 选择 RefWorks 或 EndNote（RIS）。

**Web of Science / Scopus**：Export → **RIS** 或 **BibTeX**（含摘要）。

**Embase / Cochrane Library**：Export → **RIS**。

**PubMed**：Send to → Citation manager，得到 `.nbib`（也可用「① 检索与去重」在线检索）。

**Zotero / Mendeley**：右键集合 → Export Collection → **CSL JSON**。
""")

        up_files = st.file_uploader(
            "上传题录文件（可多选，混合格式也行）",
            type=["txt", "ris", "enw", "nbib", "medline", "bib", "json", "csv", "tsv"],
            accept_multiple_files=True, key="import_files")

        st.markdown("**或直接粘贴**")
        paste_text = st.text_area(
            "粘贴导出的文本（RefWorks / RIS / 知网表格均可）", height=150,
            placeholder="RT Journal Article\nA1 王伟;李娜;\nT1 他汀类药物对老年人心血管事件的影响\n"
                        "JF 中华心血管病杂志\nYR 2021\nAB 目的：系统评价……\nER")

        col_i1, col_i2 = st.columns(2)
        with col_i1:
            src_db = st.text_input("来源数据库标签（可留空自动识别）",
                                   placeholder="如：知网、万方、Embase")
        with col_i2:
            merge_mode = st.radio("导入方式", ["合并到现有记录", "替换现有记录"],
                                  horizontal=True, index=0)

        if st.button("解析并导入题录", type="primary", key="import_records"):
            batches: list[tuple[str, bytes]] = []
            for f in (up_files or []):
                batches.append((f.name, f.getvalue()))
            if paste_text.strip():
                batches.append(("粘贴内容.txt", paste_text.encode("utf-8")))

            if not batches:
                st.warning("请先上传文件或粘贴文本")
            else:
                result = importers.parse_many(batches, source_db=src_db.strip())
                reports = result["reports"]
                records = result["records"]

                ok_files = [r for r in reports if r["ok"]]
                bad_files = [r for r in reports if not r["ok"]]
                if ok_files:
                    st.success(f"成功解析 {len(ok_files)} 个文件，共 {len(records)} 条记录")
                    st.dataframe(pd.DataFrame([{
                        "文件": r["filename"], "格式": r["label"],
                        "编码": r["encoding"], "记录数": len(r["records"]),
                    } for r in ok_files]), width="stretch", hide_index=True)
                for r in bad_files:
                    st.error(f"**{r['filename']}** 解析失败（识别为 {r['label']}）")
                    for w in r["warnings"]:
                        st.caption("· " + w)

                warn_all = [f"{r['filename']}：{w}" for r in ok_files for w in r["warnings"]]
                if warn_all:
                    with st.expander(f"数据质量提示（{len(warn_all)} 条）", expanded=True):
                        for w in warn_all:
                            st.warning(w)

                if records:
                    base = [] if merge_mode == "替换现有记录" else list(st.session_state.papers)
                    merged = base + records
                    uni, dst = searching.deduplicate(merged)
                    st.session_state.papers = merged
                    st.session_state.screened = uni
                    st.session_state.dedup_stats = dst
                    st.session_state.import_reports = [
                        {"文件": r["filename"], "格式": r["label"], "编码": r["encoding"],
                         "记录数": len(r["records"])} for r in ok_files]
                    srcs = sorted({r.get("source_db", "") for r in records if r.get("source_db")})
                    st.session_state.project["databases"] = sorted(
                        set(st.session_state.project.get("databases", [])) | set(srcs))
                    add_log("外部文献导入",
                            f"{len(ok_files)} 个文件，{len(records)} 条；去重后 {len(uni)} 条")
                    st.info(f"已并入：现有 {len(base)} 条 + 导入 {len(records)} 条 "
                            f"→ 去重后 **{len(uni)} 条**"
                            f"（按 DOI 剔除 {dst.get('by_doi', 0)}，"
                            f"题名剔除 {dst.get('by_title', 0)}，"
                            f"相似度剔除 {dst.get('by_similarity', 0)}）")

    # ================= 页签 2：全文 PDF / CAJ =================
    with imp_tabs[1]:
        st.markdown("上传已下载的 **PDF** 或 **CAJ**（知网格式）。格式按文件内容判断，扩展名写错也能识别。")
        st.caption("CAJ 是知网私有格式。若解析不完整，建议在 CAJViewer 中「另存为 PDF」后重新上传，"
                   "识别质量最高。")

        up_ft = st.file_uploader(
            "上传全文（可多选，PDF 与 CAJ 可混合）", type=["pdf", "caj"],
            accept_multiple_files=True, key="import_fulltext")

        if not up_ft:
            st.caption("选好文件后点下面的按钮开始解析。")

        if st.button("解析全部全文", type="primary", key="parse_fulltext",
                     disabled=not up_ft):
            if up_ft:
                store = st.session_state.setdefault("_fulltext", {})
                ok_n, bad_n = 0, 0
                new_records = []
                for f in up_ft:
                    res = fulltext.parse_document(f.getvalue(), f.name)
                    if res["ok"]:
                        meta = res.get("meta", {}) or {}
                        title = (meta.get("title_guess") or "").strip() \
                            or os.path.splitext(f.name)[0]
                        doi = (meta.get("doi") or "").strip()
                        year = (meta.get("year") or "").strip()
                        payload = {
                            "text": res["text"], "format": res["format"],
                            "chars": res["chars"], "source": "手动上传",
                            "meta": meta,
                        }
                        # 关键修复：用 DOI 与题名双键存储，
                        # 筛选时是按 DOI/题名查找的，存文件名永远匹配不上
                        for _k in {_norm_doi_key(doi), title}:
                            if _k:
                                store[_k] = payload
                        # 生成题录记录，使其真正进入筛选列表
                        rec = importers._blank_record()
                        rec.update({
                            "title": title, "doi": doi, "year": year,
                            "pub_date": year,
                            "abstract": fulltext.screening_excerpt(res["text"], 900),
                            "source_db": "PDF上传", "import_file": f.name,
                            "pub_types": res["format"].upper() + " 全文",
                        })
                        new_records.append(rec)
                        ok_n += 1
                    else:
                        bad_n += 1
                    st.markdown(f"**{f.name}** — 识别为 {res['format'].upper()}，"
                                f"{res['chars']} 字"
                                + ("（疑似扫描版）" if res.get("scanned") else ""))
                    for w in res["warnings"]:
                        st.warning(w)
                    if res["ok"]:
                        meta = res.get("meta", {})
                        if meta.get("title_guess"):
                            st.caption(f"题名识别：{meta['title_guess']}")
                        with st.expander("预览正文前 1200 字"):
                            st.text(res["text"][:1200])
                    st.markdown("---")

                # 把解析出的题录并入检索池，自动去重后进入筛选列表
                if new_records:
                    merged = list(st.session_state.papers) + new_records
                    uni, dst = searching.deduplicate(merged)
                    st.session_state.papers = merged
                    st.session_state.screened = uni
                    st.session_state.dedup_stats = dst
                st.success(f"解析完成：成功 {ok_n} 个，失败 {bad_n} 个"
                           + (f"；已加入筛选列表 {len(new_records)} 条" if new_records else ""))
                add_log("上传全文解析",
                        f"{len(up_ft)} 个文件，成功 {ok_n}，入列表 {len(new_records)}")

        # 已就绪的全文
        store = st.session_state.get("_fulltext") or {}
        if store:
            st.markdown(f"#### 已就绪的全文（{len(store)} 份）")
            st.dataframe(pd.DataFrame([{
                "来源文件": k, "格式": v.get("format", "").upper(),
                "字数": v.get("chars", 0), "渠道": v.get("source", ""),
            } for k, v in store.items()]), width="stretch", hide_index=True)
            st.caption("这些全文会在「③ 文献筛选」中作为 AI 判断依据，优先于摘要使用。")

    # ================= 页签 3：自主搜寻 =================
    with imp_tabs[2]:
        st.markdown(
            "按 DOI / PMID / PMCID 依次查询 **PMC → Europe PMC → Unpaywall → "
            "Semantic Scholar → 预印本平台**，自动下载合法的开放获取副本。")
        st.info(
            "**说明**：知网 / 万方 / 维普无公开开放获取接口，程序不会绕过订阅限制。"
            "中文文献请从机构渠道下载后用左侧「全文 PDF / CAJ」上传——CAJ 已支持解析。",
            icon="ℹ️")

        cand = st.session_state.screened or st.session_state.papers
        c1, c2, c3 = st.columns([1.2, 1.2, 1.6])
        with c1:
            ft_limit = st.number_input("本次搜寻上限（篇）", 1, 200, 20,
                                       help="外部接口有速率限制，建议分批进行")
        with c2:
            ft_mail = st.text_input("联系邮箱（Unpaywall 要求）", value=entrez_email,
                                    help="需填真实邮箱，Unpaywall 会校验")
        with c3:
            st.caption(f"候选文献 {len(cand)} 篇。只有带 DOI/PMID/PMCID 的记录能被自动定位。")

        if st.button("开始自动搜寻", type="primary", key="auto_search_ft"):
            if not cand:
                st.warning("请先在「题录文件」页签导入文献，或先用「① 检索与去重」检索")
            else:
                bar = st.progress(0.0)
                txt = st.empty()

                def _cb(frac, text):
                    bar.progress(min(1.0, max(0.0, frac)))
                    txt.text(text)

                with st.spinner("正在向开放获取来源查询…"):
                    out = fulltext_search.locate_batch(
                        cand, email=ft_mail, limit=int(ft_limit), progress=_cb)
                bar.empty()
                txt.empty()
                st.session_state["_ft_search"] = out
                add_log("全文自主搜寻",
                        f"尝试 {out['attempted']} 篇，找到 {out['found']} 篇")
                st.success(f"完成：{out['found']}/{out['attempted']} 篇找到全文")

        ft = st.session_state.get("_ft_search")
        if ft:
            st.markdown("#### 搜寻结果")
            st.dataframe(pd.DataFrame([{
                "题名": (r["title"] or "")[:60],
                "是否找到": "✅ 是" if r["found"] else "— 否",
                "来源": r["source"] or "",
                "已取字符数": r["chars"],
            } for r in ft["results"]]), width="stretch", hide_index=True,
                height=min(400, 40 + 32 * len(ft["results"])))

            got = [r for r in ft["results"] if r["found"]]
            if got:
                st.markdown(f"#### 已获取全文（{len(got)} 篇）")
                for i, r in enumerate(got[:20]):
                    with st.expander(f"{i+1}. {(r['title'] or '')[:70]}　[{r['source']}]"):
                        if r["chars"]:
                            st.caption(f"正文 {r['chars']} 字")
                            st.text((r["text"] or "")[:1500])
                        else:
                            st.caption("已下载 PDF，可点下方按钮解析")
                        if r["pdf_url"]:
                            st.markdown(f"原文地址：{r['pdf_url']}")
                if st.button("将已下载的 PDF 解析为正文", key="parse_auto_pdf"):
                    parsed_n, fail_n = 0, 0
                    store = st.session_state.setdefault("_fulltext", {})
                    for r in got:
                        raw = r.get("pdf_bytes") or b""
                        if not raw:
                            continue
                        fr = fulltext.parse_document(raw, "auto.pdf")
                        if fr["ok"]:
                            store[r["doi"] or r["title"]] = {
                                "text": fr["text"], "source": r["source"],
                                "format": fr["format"], "chars": fr["chars"],
                            }
                            parsed_n += 1
                        else:
                            fail_n += 1
                    st.success(f"解析成功 {parsed_n} 篇"
                               + (f"，失败 {fail_n} 篇" if fail_n else ""))
                    add_log("解析自动下载的全文", f"成功 {parsed_n}，失败 {fail_n}")

            no_id = [r for r in ft["results"] if not r["found"]]
            if no_id:
                with st.expander(f"未找到全文的 {len(no_id)} 篇及原因"):
                    for r in no_id[:30]:
                        st.markdown(f"**{(r['title'] or '')[:60]}**")
                        for t in r.get("tried", []):
                            st.caption(f"· {t['来源']}：{t['结果']}")
                        for w in r.get("warnings", []):
                            st.caption(f"· {w}")

    # ================= 汇总预览 =================
    st.markdown("---")
    _n_rec = len(st.session_state.get("papers") or [])
    _n_ft = len(st.session_state.get("_fulltext") or {})
    m1, m2, m3 = st.columns(3)
    m1.metric("题录记录", _n_rec)
    m2.metric("已就绪全文", _n_ft)
    m3.metric("去重后待筛", len(st.session_state.get("screened") or []))

    if st.session_state.get("import_reports"):
        with st.expander("本次已导入的题录文件"):
            st.dataframe(pd.DataFrame(st.session_state.import_reports),
                         width="stretch", hide_index=True)

    if st.session_state.papers:
        imported = [p for p in st.session_state.papers
                    if p.get("source_db") and p.get("source_db") != "PubMed"]
        if imported:
            with st.expander(f"库外记录预览（{len(imported)} 条）"):
                st.dataframe(
                    pd.DataFrame(imported)[["source_db", "title", "first_author",
                                            "journal", "year", "doi"]].head(200),
                    width="stretch", height=280, hide_index=True)
                st.caption("这些记录已进入统一去重池，可在「③ 文献筛选」中一起做 AI 预筛。")

    _next_hint(1, "题录与全文都准备好后，进入「文献筛选」——有全文的文献会按全文判断。", 2)




# =============================================================================
# ③ 文献筛选
# =============================================================================
if STEP == 2:
    st.header("AI 预筛 + 人工复核")
    st.caption("AI 做三分类预筛，你逐篇复核最终纳入排除。")
    with st.expander("这一步的方法学要点", expanded=False):
        st.markdown("""
**AI 的边界**：只做「可能纳入 / 可能排除 / 需人工判断」三分类，不做决策。
Cochrane 要求筛选由至少两名评价者独立完成，AI 只能作为效率工具。

**全文优先**：若该文献已上传全文，AI 会用全文判断而非摘要，准确率显著更高。
**一致性**：可用双次独立调用的 Cohen's κ 量化 AI 判断的稳定性（κ 高表示稳定，但不等于正确）。
        """)


    inc = st.session_state.project.get("inclusion", "")
    exc = st.session_state.project.get("exclusion", "")

    # 有全文的记录：把全文片段作为筛选依据（比摘要信息量大得多）
    _ft_store = st.session_state.get("_fulltext") or {}
    if _ft_store:
        st.info(f"已就绪 {len(_ft_store)} 份全文。有全文的文献将按全文判断，"
                "其余按摘要判断。", icon="📄")

    if st.button("开始 AI 预筛", type="primary"):
        if not st.session_state.screened:
            st.warning("请先完成检索")
        elif not api_key:
            st.warning("AI 预筛需要 API Key；也可跳过此步直接人工筛选")
        else:
            bar = st.progress(0.0)
            txt = st.empty()

            def cb(frac, text):
                bar.progress(min(1.0, max(0.0, frac)))
                txt.text(text)

            # 为每条记录挂上可用的全文片段
            prepared = []
            for rec in st.session_state.screened:
                item = dict(rec)
                key_hit = None
                for k in (_norm_doi_key(rec.get("doi", "")), rec.get("title", "")):
                    if k and k in _ft_store:
                        key_hit = k
                        break
                if key_hit:
                    item["fulltext_excerpt"] = fulltext.screening_excerpt(
                        _ft_store[key_hit].get("text", ""), limit=3500)
                prepared.append(item)

            st.session_state.screened = aiassist.screen_batch(
                api_key, prepared, inc, exc,
                model=ai_model, base_url=ai_base, progress=cb)
            bar.empty()
            txt.empty()
            n_full = sum(1 for p in prepared if p.get("fulltext_excerpt"))
            add_log("AI 预筛",
                    f"共 {len(st.session_state.screened)} 篇，其中 {n_full} 篇基于全文")
            st.success(f"预筛完成（{n_full} 篇基于全文判断）")
            st.rerun()

    if st.session_state.screened:
        df_s = pd.DataFrame(st.session_state.screened)

        # ---- 三色统计 ----
        vals = df_s.get("ai_decision", pd.Series([""] * len(df_s))).astype(str)
        n_inc = int(vals.str.contains("纳入").sum())
        n_exc = int(vals.str.contains("排除").sum())
        n_unk = int((vals.str.contains("判断") | vals.str.contains("质疑")).sum())
        n_none = int((vals.str.len() == 0).sum())
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("🟢 建议纳入", n_inc)
        c2.metric("🔴 建议排除", n_exc)
        c3.metric("🟡 需人工判断", n_unk)
        c4.metric("⚪ 未判定", n_none)

        if "ai_confidence" in df_s.columns:
            low_conf = int((pd.to_numeric(df_s["ai_confidence"], errors="coerce") < 0.6).sum())
            if low_conf:
                st.caption(f"其中 {low_conf} 篇 AI 自评置信度 < 0.6，建议优先人工复核")

        # ---- 预览 ----
        prev_cols = [c for c in ("title", "ai_decision", "ai_confidence", "decision_reason")
                     if c in df_s.columns]
        if prev_cols:
            preview = df_s[prev_cols].copy()
            preview.insert(0, "序号", range(1, len(preview) + 1))
            preview["title"] = preview["title"].astype(str).str.slice(0, 70)
            styled = preview.style.apply(lambda col: [decision_css(v) for v in col],
                                        subset=["ai_decision"]) if "ai_decision" in preview.columns else preview
            st.dataframe(styled, width="stretch", hide_index=True, height=280)

        # ---- AI 稳定性检验 ----
        with st.expander("AI 预筛稳定性检验（双次独立调用，Cohen's κ）"):
            st.caption("抽检前 N 篇，让模型独立判断两次并计算一致性。"
                       "κ 高说明该批文献的判断稳定；κ 低说明需要更多人工介入。")
            n_sample = st.slider("抽检篇数", 10, 60, 20, step=5)
            if st.button("运行稳定性检验"):
                if not api_key:
                    st.warning("需要 API Key")
                else:
                    with st.spinner("正在双次调用…"):
                        kap = aiassist.dual_screen_agreement(
                            api_key, st.session_state.screened, inc, exc,
                            model=ai_model, base_url=ai_base, n_sample=n_sample)
                    if kap.get("ok"):
                        st.metric("Cohen's κ", fmt(kap["kappa"]))
                        st.write(f"一致性等级：{kap['interpretation']}；样本 {kap['sample_size']} 篇")
                        st.info(kap["note"])
                        add_log("AI 稳定性检验", f"κ={fmt(kap['kappa'])}，n={kap['sample_size']}")
                    else:
                        st.warning(kap.get("message", "无法计算"))

        # ---- 人工复核（分页） ----
        st.subheader("人工复核表")
        PAGE = 20
        total = len(st.session_state.screened)
        pages = max(1, math.ceil(total / PAGE))
        st.session_state.setdefault("review_page", 0)
        st.session_state.review_page = max(0, min(st.session_state.review_page, pages - 1))

        pc1, pc2, pc3 = st.columns([1, 2, 1])
        with pc1:
            if st.button("◀ 上一页", disabled=st.session_state.review_page <= 0):
                st.session_state.review_page -= 1
                st.rerun()
        with pc2:
            st.markdown(f"<div style='text-align:center;padding-top:8px'>第 "
                        f"<b>{st.session_state.review_page + 1}</b> / {pages} 页"
                        f"（共 {total} 篇）</div>", unsafe_allow_html=True)
        with pc3:
            if st.button("下一页 ▶", disabled=st.session_state.review_page >= pages - 1):
                st.session_state.review_page += 1
                st.rerun()

        start = st.session_state.review_page * PAGE
        end = min(start + PAGE, total)
        for idx in range(start, end):
            row = st.session_state.screened[idx]
            key_id = str(row.get("pmid") or row.get("doi") or idx)
            head = f"{idx + 1}. {str(row.get('title',''))[:110]}"
            with st.expander(head):
                st.markdown(f"**题名**：{row.get('title','')}")
                st.markdown(f"**来源**：{row.get('journal','')} · {row.get('year','')} · "
                            f"{row.get('pub_types','')}")
                st.markdown(f"**摘要**：{str(row.get('abstract',''))[:1200] or '（无摘要）'}")
                st.markdown(f"**AI 判断**：{decision_badge(row.get('ai_decision',''))}",
                            unsafe_allow_html=True)
                if row.get("decision_reason"):
                    st.markdown(f"**AI 理由**：{row['decision_reason']}")
                if row.get("hit_exclusion"):
                    st.caption("命中排除条目：" + "；".join(map(str, row["hit_exclusion"])))
                if row.get("ai_confidence") is not None:
                    st.caption(f"AI 自评置信度：{fmt(row.get('ai_confidence'), 2)}")

                opts = ["", "纳入", "排除", "待定"]
                saved = row.get("final_decision", "") or ""
                sel = opts.index(saved) if saved in opts else 0
                fc1, fc2 = st.columns(2)
                with fc1:
                    final = st.selectbox("最终决策", opts, index=sel,
                                         key=f"dec_{key_id}")
                with fc2:
                    reason_opts = ["", "非目标人群", "非目标干预", "无对照/设计不符",
                                   "结局不符", "重复发表", "无法获取全文", "数据不可用"]
                    saved_r = row.get("exclude_reason", "")
                    r_idx = reason_opts.index(saved_r) if saved_r in reason_opts else 0
                    excl_r = st.selectbox("排除原因（结构化）", reason_opts,
                                          index=r_idx, key=f"exc_{key_id}")
                other_r = st.text_input("其他排除原因（可空）", value=row.get("other_reason", ""),
                                        key=f"oth_{key_id}")

                st.session_state.screened[idx]["final_decision"] = final
                st.session_state.screened[idx]["exclude_reason"] = excl_r
                st.session_state.screened[idx]["other_reason"] = other_r

        # ---- 归档已排除 ----
        n_marked = sum(1 for s in st.session_state.screened if s.get("final_decision") == "排除")
        rc1, rc2 = st.columns([3, 1])
        with rc1:
            st.markdown(f"当前标记 **排除 {n_marked} 篇**；已归档 **{len(st.session_state.archived)} 篇**。"
                        "归档后仍计入 PRISMA「排除」计数，保证流程图数字闭合。")
        with rc2:
            if st.button("归档已排除论文", disabled=n_marked == 0):
                moved = [s for s in st.session_state.screened if s.get("final_decision") == "排除"]
                st.session_state.archived.extend(moved)
                st.session_state.screened = [s for s in st.session_state.screened
                                             if s.get("final_decision") != "排除"]
                add_log("归档排除论文", f"{len(moved)} 篇")
                st.success(f"已归档 {len(moved)} 篇")
                st.rerun()

        # ---- 一致性 ----
        st.subheader("筛选一致性")
        st.caption("若做过双人独立筛选，可在此录入第一/第二评价者结果并计算 κ。")
        reviewers = pd.DataFrame({
            "研究": [str(s.get("title", ""))[:40] for s in st.session_state.screened[:30]],
            "评价者1": [s.get("reviewer1", "") or s.get("final_decision", "") for s in
                        st.session_state.screened[:30]],
            "评价者2": [s.get("reviewer2", "") for s in st.session_state.screened[:30]],
        })
        edited = st.data_editor(reviewers, width="stretch", num_rows="fixed",
                                key="reviewer_editor")
        if st.button("计算 κ"):
            a = [x for x in edited["评价者1"].astype(str) if x.strip()]
            b = [x for x in edited["评价者2"].astype(str) if x.strip()]
            if len(a) >= 3 and len(a) == len(b):
                kap = stats.cohen_kappa(a, b)
                if kap.get("ok"):
                    st.metric("Cohen's κ", fmt(kap["kappa"]))
                    st.write(f"{kap['interpretation']}（n={kap['n']}）")
                    st.info(kap["message"])
                else:
                    st.warning(kap.get("message"))
            else:
                st.warning("两个评价者列都需填写，且条目数一致（至少 3 条）")

        st.download_button("下载筛选结果（Excel）",
                           xlsx_io.dataframe_to_xlsx(pd.DataFrame(st.session_state.screened), "筛选结果"),
                           file_name="筛选结果.xlsx", mime=xlsx_io.XLSX_MIME)
    else:
        st.info("请先在「① 检索与去重」检索，或在「② 外部文献导入」导入其他数据库的文献")

    _next_hint(2, "筛选完成后，把纳入研究的效应量录入「数据与效应量」。", 3)


# =============================================================================
# ④ 数据与效应量
# =============================================================================
if STEP == 3:
    st.header("数据录入与效应量计算")
    st.caption("按纳入研究的数据计算效应量，支持 8 种分析形式。")
    with st.expander("这一步的方法学要点", expanded=False):
        st.markdown("""
**二分类**：零事件时加 0.5 连续性校正；建议用 Mantel-Haenszel 法做敏感性分析。
**连续型**：工具不一致时必须用 SMD（Hedges g 含小样本校正），不可直接合并 MD。
**单组率**：比例接近 0 或 1 时用 Freeman-Tukey 转换更稳健，但回转换为近似值。
**诊断**：必须用双变量模型同时考虑敏感度与特异度，分别合并会忽略阈值效应导致偏倚。
        """)


    KIND = st.selectbox("分析形式", [
        "干预性 · 二分类（OR/RR/RD）",
        "干预性 · 连续型（MD/SMD）",
        "单组率 / 患病率",
        "相关系数",
        "生存分析（HR）",
        "剂量反应",
        "诊断准确性（双变量模型）",
        "通用（已有 TE + seTE）",
    ], index=0)

    st.caption("方式一：直接粘贴表格（从 Excel 复制，含表头）。"
               "方式二：下载模板填写后上传。所有效应量由下方算法在本地计算，AI 不参与数值生成。")

    def template_for(kind: str) -> pd.DataFrame:
        if kind.startswith("干预性 · 二分类"):
            return pd.DataFrame({
                "Study": ["研究A", "研究B"],
                "e1": [12, 30], "n1": [120, 210],
                "e2": [25, 48], "n2": [118, 205],
                "year": [2020, 2022],
            })
        if kind.startswith("干预性 · 连续型"):
            return pd.DataFrame({
                "Study": ["研究A", "研究B"],
                "m1": [8.2, 7.5], "sd1": [2.1, 1.9], "n1": [60, 80],
                "m2": [9.8, 8.4], "sd2": [2.3, 2.0], "n2": [58, 79],
                "year": [2020, 2022],
            })
        if kind.startswith("单组率"):
            return pd.DataFrame({
                "Study": ["研究A", "研究B"], "events": [18, 42],
                "total": [200, 350], "year": [2020, 2022],
            })
        if kind.startswith("相关系数"):
            return pd.DataFrame({"Study": ["研究A", "研究B"], "r": [0.32, 0.45],
                                 "n": [120, 210], "year": [2020, 2022]})
        if kind.startswith("生存"):
            return pd.DataFrame({"Study": ["研究A", "研究B"], "HR": [0.82, 0.75],
                                 "ci_low": [0.68, 0.60], "ci_high": [0.99, 0.94],
                                 "year": [2020, 2022]})
        if kind.startswith("诊断"):
            return pd.DataFrame({"Study": ["研究A", "研究B"], "TP": [85, 60],
                                 "FP": [10, 12], "FN": [15, 9], "TN": [90, 78],
                                 "year": [2020, 2022]})
        return pd.DataFrame({"Study": ["研究A", "研究B"], "TE": [-0.32, -0.21],
                             "seTE": [0.12, 0.09], "year": [2020, 2022]})

    if KIND.startswith("剂量反应"):
        st.info("剂量反应需要每个研究多个剂量组，请在下方逐研究录入。")
        n_study = st.number_input("研究数", 2, 20, 3)
        dr_doses, dr_cases, dr_totals, dr_labels = [], [], [], []
        for i in range(int(n_study)):
            with st.expander(f"研究 {i + 1}", expanded=(i == 0)):
                c1, c2 = st.columns([2, 3])
                label = c1.text_input("研究名", f"Study{i+1}", key=f"drl_{i}")
                doses_txt = c2.text_input("剂量（逗号分隔，首个为参照）", "0, 10, 20, 30",
                                          key=f"drd_{i}")
                cases_txt = c1.text_input("事件数（与剂量对应）", "10, 18, 25, 30", key=f"drc_{i}")
                total_txt = c2.text_input("各剂量组人数", "200, 198, 195, 190", key=f"drt_{i}")
                try:
                    dr_doses.append([float(x) for x in doses_txt.split(",") if x.strip()])
                    dr_cases.append([float(x) for x in cases_txt.split(",") if x.strip()])
                    dr_totals.append([float(x) for x in total_txt.split(",") if x.strip()])
                    dr_labels.append(label)
                except ValueError:
                    st.error("请用数字并以逗号分隔")
        if st.button("计算剂量反应斜率"):
            dr = effects.dose_response(dr_doses, dr_cases, dr_totals, dr_labels)
            st.session_state.meta_data = pd.DataFrame({
                "Study": dr["labels"], "TE": dr["yi"], "seTE": dr["sei"],
            })
            st.session_state["_meta_measure"] = "SLOPE"
            st.session_state["_meta_log"] = False
            st.success(f"有效研究 {dr['n_valid']} 项，已送入统计合成")
            for n in dr["notes"]:
                st.caption(n)

    elif KIND.startswith("通用"):
        up = st.file_uploader("上传 CSV（需含 Study, TE, seTE）", type=["csv"], key="up_generic")
        if up is not None:
            df = pd.read_csv(up)
            st.session_state.meta_data = df
            st.session_state["_meta_measure"] = "GEN"
            st.session_state["_meta_log"] = False
            st.dataframe(df, width="stretch", height=260)

    else:
        tpl = template_for(KIND)
        st.download_button("下载录入模板（CSV）", tpl.to_csv(index=False).encode("utf-8-sig"),
                           file_name="录入模板.csv", mime="text/csv")
        raw = st.text_area("粘贴表格（首行为表头，Tab 或逗号分隔）", height=150,
                           placeholder="Study\te1\tn1\te2\tn2\n研究A\t12\t120\t25\t118")
        use_paste = st.button("解析粘贴内容")
        if use_paste and raw.strip():
            try:
                sep = "\t" if "\t" in raw.split("\n")[0] else ","
                df_p = pd.read_csv(io.StringIO(raw.strip()), sep=sep)
                st.session_state["_pasted_df"] = df_p
                st.success(f"已解析 {len(df_p)} 行")
            except Exception as e:
                st.error(f"解析失败：{e}")

        up = st.file_uploader("或上传 CSV", type=["csv"], key=f"up_{KIND}")
        df_in = None
        if up is not None:
            df_in = pd.read_csv(up)
        elif st.session_state.get("_pasted_df") is not None:
            df_in = st.session_state["_pasted_df"]

        if df_in is not None:
            st.dataframe(df_in, width="stretch", height=220)
            c1, c2 = st.columns(2)
            with c1:
                if KIND.startswith("干预性 · 二分类"):
                    measure = st.radio("效应量", ["OR", "RR", "RD"], horizontal=True)
                elif KIND.startswith("干预性 · 连续型"):
                    measure = st.radio("效应量", ["MD", "SMD"], horizontal=True)
                elif KIND.startswith("单组率"):
                    measure = st.radio("转换方法", ["logit", "FT", "PRAW"], horizontal=True)
                elif KIND.startswith("相关系数"):
                    measure = "ZCOR"
                elif KIND.startswith("生存"):
                    measure = "HR"
                else:
                    measure = "DTA"
            with c2:
                if KIND.startswith("干预性 · 二分类"):
                    cc = st.number_input("零事件连续性校正量", 0.0, 1.0, 0.5, 0.05)
                else:
                    cc = 0.5

            if st.button("计算效应量", type="primary"):
                try:
                    labels = df_in["Study"].astype(str).tolist() if "Study" in df_in.columns \
                        else [f"研究{i+1}" for i in range(len(df_in))]
                    if KIND.startswith("干预性 · 二分类"):
                        eff = effects.binary_2x2(df_in["e1"], df_in["n1"], df_in["e2"],
                                                 df_in["n2"], measure=measure, cc=cc,
                                                 study_labels=labels)
                        yi, sei = eff["yi"], eff["sei"]
                        log_scale = eff["log_scale"]
                    elif KIND.startswith("干预性 · 连续型"):
                        eff = effects.continuous(df_in["m1"], df_in["sd1"], df_in["n1"],
                                                 df_in["m2"], df_in["sd2"], df_in["n2"],
                                                 measure=measure, study_labels=labels)
                        yi, sei = eff["yi"], eff["sei"]
                        log_scale = False
                    elif KIND.startswith("单组率"):
                        eff = effects.single_proportion(df_in["events"], df_in["total"],
                                                        transform=measure, study_labels=labels)
                        yi, sei = eff["yi"], eff["sei"]
                        log_scale = False
                    elif KIND.startswith("相关系数"):
                        eff = effects.correlation(df_in["r"], df_in["n"], study_labels=labels)
                        yi, sei = eff["yi"], eff["sei"]
                        log_scale = False
                    elif KIND.startswith("生存"):
                        eff = effects.hazard_ratio_from_ci(df_in["HR"], df_in["ci_low"],
                                                           df_in["ci_high"], labels)
                        yi, sei = eff["yi"], eff["sei"]
                        log_scale = True
                    else:  # 诊断准确性：数据单独保存，不走通用合并
                        eff = effects.diagnostic_2x2(df_in["TP"], df_in["FP"], df_in["FN"],
                                                     df_in["TN"], labels)
                        st.session_state.dta_data = eff
                        st.success(f"诊断数据已就绪（{int(np.isfinite(eff['y1']).sum())} 项），"
                                   "请到「⑤ 统计合成」运行双变量模型")
                        for n in eff["notes"]:
                            st.caption(n)
                        add_log("诊断四格表", f"{len(labels)} 项")
                        eff = None  # 标记：本次不做通用逆方差合并

                    if eff is not None:
                        out = pd.DataFrame({
                            "Study": labels, "TE": yi, "seTE": sei,
                            "效应量": [effects.back_transform(v, v, v, measure)[0]
                                       if log_scale else v for v in yi],
                            "95%CI下": [effects.back_transform(v, v - 1.96 * s, v - 1.96 * s,
                                                              measure)[0] if log_scale
                                       else v - 1.96 * s for v, s in zip(yi, sei)],
                            "95%CI上": [effects.back_transform(v, v + 1.96 * s, v + 1.96 * s,
                                                              measure)[0] if log_scale
                                       else v + 1.96 * s for v, s in zip(yi, sei)],
                        })
                        if "year" in df_in.columns:
                            out["year"] = df_in["year"].values
                        st.session_state.meta_data = out.rename(
                            columns={"效应量": "effect", "95%CI下": "ci_low",
                                     "95%CI上": "ci_high"})
                        st.session_state["_meta_measure"] = measure
                        st.session_state["_meta_log"] = log_scale
                        st.success(f"已计算 "
                                   f"{int(np.isfinite(np.asarray(yi)).sum())} 项研究的效应量")
                        if eff.get("notes"):
                            for n in eff["notes"]:
                                st.caption(n)
                        add_log("效应量计算", f"{KIND} / {measure}，{len(labels)} 项")
                except Exception as e:
                    st.error(f"计算失败：{e}")

    # 展示当前数据
    if st.session_state.meta_data is not None:
        st.subheader("当前分析数据集")
        st.dataframe(st.session_state.meta_data, width="stretch", height=280)
        st.download_button("下载分析数据（Excel）",
                           xlsx_io.dataframe_to_xlsx(st.session_state.meta_data, "分析数据"),
                           file_name="分析数据.xlsx", mime=xlsx_io.XLSX_MIME)

    # PDF 表格提取
    with st.expander("从 PDF 中提取表格（辅助建表）"):
        pdf_file = st.file_uploader("上传文献 PDF", type=["pdf"], key="pdf_up")
        if pdf_file is not None:
            try:
                import pdfplumber
                tables = []
                with pdfplumber.open(io.BytesIO(pdf_file.getvalue())) as pdf:
                    for i, page in enumerate(pdf.pages):
                        for t in page.extract_tables():
                            if t and len(t) > 1:
                                df_t = pd.DataFrame(t[1:], columns=t[0])
                                df_t["页码"] = i + 1
                                tables.append(df_t)
                if tables:
                    st.success(f"提取到 {len(tables)} 个表格")
                    for i, t in enumerate(tables):
                        st.markdown(f"**表格 {i+1}**")
                        st.dataframe(t, width="stretch", height=180)
                else:
                    st.warning("未提取到表格，可能是扫描版 PDF（需先 OCR）")
            except Exception as e:
                st.error(f"PDF 解析失败：{e}")

    _next_hint(3, "数据就绪后，进入「统计合成」运行主分析。", 4)


# =============================================================================
# ⑤ 统计合成
# =============================================================================
if STEP == 4:
    st.header("统计合成")
    st.caption("合并效应量，做异质性、敏感性与发表偏倚分析。")
    with st.expander("这一步的方法学要点", expanded=False):
        st.markdown("""
**τ² 估计器怎么选**：连续结局首选 REML；二分类可用 PM；研究数 <5 时务必开 HKSJ 校正，
否则置信区间会过窄导致假阳性。

**预测区间**比 I² 更有临床意义：它回答"下一个同类研究可能落在什么范围"，
跨过无效线意味着未来研究可能得出相反结论。

**亚组分析**：组内 P 值说明该组有效应，**组间 P 值才说明两组有差异**，只看组内是常见误读。

**Egger 检验**：研究数 <10 时几乎检不出偏倚，"阴性"不能当作无偏倚的证据。
        """)


    if st.session_state.meta_data is None and st.session_state.dta_data is None:
        st.info("请先在「④ 数据与效应量」录入数据")
    else:
        # ---- 诊断准确性单独分支 ----
        if st.session_state.dta_data is not None:
            st.subheader("诊断准确性：双变量模型")
            if st.button("运行双变量模型", type="primary"):
                with st.spinner("拟合中…"):
                    dta = effects.bivariate_dta(st.session_state.dta_data)
                if dta.get("ok"):
                    st.session_state["_dta_result"] = dta
                else:
                    st.warning(dta.get("message"))
            dta_res = st.session_state.get("_dta_result")
            if dta_res:
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("合并敏感度", f"{dta_res['sensitivity']*100:.1f}%",
                          f"{dta_res['sens_ci'][0]*100:.1f}–{dta_res['sens_ci'][1]*100:.1f}%")
                c2.metric("合并特异度", f"{dta_res['specificity']*100:.1f}%",
                          f"{dta_res['spec_ci'][0]*100:.1f}–{dta_res['spec_ci'][1]*100:.1f}%")
                c3.metric("AUC", fmt(dta_res["auc"]))
                c4.metric("DOR", fmt(dta_res["dor"]))
                c5, c6, c7 = st.columns(3)
                c5.metric("阳性似然比 LR+", fmt(dta_res["lr_pos"], 2))
                c6.metric("阴性似然比 LR−", fmt(dta_res["lr_neg"], 2))
                c7.metric("研究数", dta_res["k"])
                st.caption(f"τ²(敏感度)={fmt(dta_res['tau1'],3)}，"
                           f"τ²(特异度)={fmt(dta_res['tau2'],3)}，"
                           f"敏感度-特异度相关 ρ={fmt(dta_res['rho'],3)}")
                for n in dta_res["notes"]:
                    st.caption(f"· {n}")
                add_log("双变量诊断模型", f"Sens={dta_res['sensitivity']:.3f}, "
                                       f"Spec={dta_res['specificity']:.3f}, AUC={dta_res['auc']:.3f}")
            st.markdown("---")

        # ---- 主分析配置 ----
        if st.session_state.meta_data is not None:
            df = st.session_state.meta_data.copy()
            cols = df.columns.tolist()
            measure = st.session_state.get("_meta_measure", "GEN")
            log_scale = st.session_state.get("_meta_log", measure in ("OR", "RR", "HR", "ZCOR"))

            st.subheader("分析设置")
            g1, g2, g3, g4 = st.columns(4)
            with g1:
                col_te = st.selectbox("效应量列", cols,
                                      index=cols.index("TE") if "TE" in cols else 0)
            with g2:
                col_se = st.selectbox("标准误列", cols,
                                      index=cols.index("seTE") if "seTE" in cols else min(1, len(cols)-1))
            with g3:
                col_study = st.selectbox("研究标签列", cols,
                                         index=cols.index("Study") if "Study" in cols else 0)
            with g4:
                tau_method = st.selectbox("τ² 估计方法", list(stats.TAU2_METHODS.keys()),
                                          index=1,
                                          format_func=lambda k: f"{k} — {stats.TAU2_METHODS[k]}")

            g5, g6, g7 = st.columns(3)
            with g5:
                model = st.radio("模型", ["random", "fixed"], horizontal=True,
                                 format_func=lambda x: "随机效应" if x == "random" else "固定效应")
            with g6:
                hksj = st.checkbox("HKSJ 校正", value=True,
                                   help="研究数少时强烈推荐，可显著降低假阳性")
            with g7:
                alpha = st.selectbox("显著性水平", [0.05, 0.01], index=0)

            yi = pd.to_numeric(df[col_te], errors="coerce").values
            sei = pd.to_numeric(df[col_se], errors="coerce").values
            labels = df[col_study].astype(str).tolist()

            # 数据校验
            bad = int((~np.isfinite(yi) | ~np.isfinite(sei) | (sei <= 0)).sum())
            if bad:
                st.warning(f"{bad} 项研究的效应量或标准误无效，将被自动排除")

            if st.button("运行主分析", type="primary"):
                res = stats.pool(yi, sei, method=tau_method, model=model,
                                 hksj=hksj, alpha=alpha)
                st.session_state["_res"] = res
                add_log("主分析", f"k={res['k']}，{tau_method}，{model}，"
                                f"est={fmt(res['estimate'])}")

            res = st.session_state.get("_res")
            if res:
                st.subheader("主分析结果")
                m1, m2, m3, m4 = st.columns(4)
                if log_scale:
                    m1.metric("合并效应量", fmt(math.exp(res["estimate"])))
                    m2.metric("95% CI", f"{fmt(math.exp(res['ci_low']))} – "
                                       f"{fmt(math.exp(res['ci_high']))}")
                else:
                    m1.metric("合并效应量", fmt(res["estimate"]))
                    m2.metric("95% CI", f"{fmt(res['ci_low'])} – {fmt(res['ci_high'])}")
                m3.metric("P 值", fmt(res["p"], 4))
                m4.metric("I²", f"{res['I2']*100:.1f}%")

                n1, n2, n3, n4 = st.columns(4)
                n1.metric("τ²", fmt(res["tau2"], 4))
                n2.metric("Q（df）", f"{fmt(res['Q'], 2)}（{res['df']}）")
                n3.metric("Q 的 P", fmt(res["p_Q"], 4))
                if math.isfinite(res.get("pi_low", math.nan)):
                    n4.metric("95% 预测区间",
                              f"{fmt(res['pi_low'])} – {fmt(res['pi_high'])}")
                for w in res.get("warn", []):
                    st.caption(f"· {w}")

                with st.expander("异质性解读"):
                    for line in stats.heterogeneity_report(res):
                        st.write("· " + line)

                # ---- 同类高被引研究参照 ----
                _sim = _similar_papers(st.session_state.project)
                if _sim is not None and len(_sim):
                    with st.expander("同类高被引研究参照（可用于讨论对比）", expanded=False):
                        st.caption("这些是文献库中与本题最相关的高被引 Meta 分析。"
                                   "可在讨论中对比效应量方向与量级，说明本研究结果是否与既往证据一致。")
                        _show_sim = _sim[["title", "journal", "year", "cited", "doi"]].rename(
                            columns={"title": "题名", "journal": "期刊",
                                     "year": "年份", "cited": "被引", "doi": "DOI"})
                        st.dataframe(_show_sim, width="stretch", hide_index=True,
                                     height=min(300, 50 + 38 * len(_show_sim)))
                else:
                    st.caption("提示：填写项目名称或 PICO 后，这里会自动列出文献库中的同类高被引研究，"
                               "供讨论时对比。")

                # ---- 结论判读：把方法学标准落到界面上 ----
                _interpret = _interp_result(res, log_scale)
                if _interpret:
                    st.markdown("#### 结论判读")
                    for _lv, _items in _interpret:
                        _icon = {"稳健": "✅", "需谨慎": "⚠️", "不足以支持结论": "⛔"}.get(_lv, "•")
                        st.markdown(f"**{_icon} {_lv}**")
                        for _it in _items:
                            st.markdown(f"- {_it}")

                # 森林图
                st.markdown("#### 森林图")
                forest = figures.forest_svg(labels, yi, sei, res,
                                            measure=measure if measure != "GEN" else "效应量",
                                            log_scale=log_scale)
                st.html(forest)
                st.download_button("下载森林图（SVG 矢量）", forest.encode("utf-8"),
                                   file_name="森林图.svg", mime="image/svg+xml")

                # 多模型对照
                with st.expander("多估计器稳健性对照（同一数据，不同 τ² 方法）"):
                    rows = []
                    for m in ["DL", "REML", "PM", "HS", "SJ", "HE"]:
                        r = stats.pool(yi, sei, method=m, model="random", hksj=True)
                        rows.append({
                            "τ²方法": m,
                            "合并效应量": math.exp(r["estimate"]) if log_scale else r["estimate"],
                            "CI下": math.exp(r["ci_low"]) if log_scale else r["ci_low"],
                            "CI上": math.exp(r["ci_high"]) if log_scale else r["ci_high"],
                            "P": r["p"], "τ²": r["tau2"], "I²(%)": r["I2"] * 100,
                        })
                    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
                    st.caption("若各估计器结论方向一致，说明结果对方法选择稳健；"
                               "若方向相反，须在讨论中如实报告这一敏感性。")

                # 敏感性分析
                st.markdown("#### 敏感性分析")
                sa1, sa2 = st.columns(2)
                with sa1:
                    if st.button("留一法（Leave-one-out）"):
                        st.session_state["_loo"] = stats.leave_one_out(
                            yi, sei, method=tau_method, model=model, hksj=hksj)
                    loo = st.session_state.get("_loo")
                    if loo:
                        loo_df = pd.DataFrame(loo)
                        loo_df["剔除研究"] = [labels[int(i)] for i in loo_df["omitted_index"]]
                        show = loo_df[["剔除研究", "estimate", "ci_low", "ci_high", "p", "I2"]]
                        st.dataframe(show, width="stretch", height=240, hide_index=True)
                        base = res["estimate"]
                        drift = loo_df["estimate"] - base
                        worst = loo_df.loc[drift.abs().idxmax()]
                        st.caption(f"影响最大：剔除「{worst['剔除研究']}」后合并效应量变为 "
                                   f"{fmt(worst['estimate'])}（原 {fmt(base)}）")
                with sa2:
                    if st.button("累积 Meta 分析（按输入顺序）"):
                        order = None
                        if "year" in df.columns:
                            yrs = pd.to_numeric(df["year"], errors="coerce").fillna(9999).values
                            order = list(np.argsort(yrs))
                        st.session_state["_cum"] = stats.cumulative(
                            yi, sei, labels=labels, order=order,
                            method=tau_method, model=model)
                    cum = st.session_state.get("_cum")
                    if cum:
                        cum_df = pd.DataFrame(cum)[["added", "n_included", "estimate",
                                                    "ci_low", "ci_high", "p", "I2"]]
                        st.dataframe(cum_df, width="stretch", height=240, hide_index=True)
                        st.caption("累积分析展示证据随研究累加的变化，"
                                   "若效应量随后期研究趋于稳定，说明结论较稳健")

                # 亚组与回归
                st.markdown("#### 亚组分析与 Meta 回归")
                cand = [c for c in cols if c not in (col_te, col_se)]
                sb1, sb2 = st.columns(2)
                with sb1:
                    sub_col = st.selectbox("亚组变量（分类）", ["（不适用）"] + cand)
                    if sub_col != "（不适用）" and st.button("运行亚组分析"):
                        sg = stats.subgroup(yi, sei, df[sub_col].astype(str).values,
                                            method=tau_method, model=model, hksj=hksj)
                        if sg["ok"]:
                            st.session_state["_subgroup"] = (sg, sub_col)
                        else:
                            st.warning(sg["message"])
                    if st.session_state.get("_subgroup"):
                        sg, scol = st.session_state["_subgroup"]
                        st.dataframe(pd.DataFrame(sg["levels"]), width="stretch",
                                     hide_index=True)
                        st.write(f"组间差异 Q_between = {fmt(sg['q_between'], 2)}，"
                                 f"df = {sg['df']}，P = {fmt(sg['p_between'], 4)}")
                with sb2:
                    num_cols = [c for c in cand if pd.api.types.is_numeric_dtype(df[c])]
                    reg_cols = st.multiselect("Meta 回归协变量（数值型）", num_cols)
                    if reg_cols and st.button("运行 Meta 回归"):
                        reg = stats.meta_regression(yi, sei,
                                                    {c: pd.to_numeric(df[c], errors="coerce").values
                                                     for c in reg_cols}, method="REML")
                        if reg.get("ok"):
                            st.dataframe(pd.DataFrame(reg["coefficients"]),
                                         width="stretch", hide_index=True)
                            st.caption(f"残余 τ²={fmt(reg['tau2_residual'],4)}，"
                                       f"R²={fmt(reg['R2'],3)}，"
                                       f"模型检验 P={fmt(reg['p_model'],4)}")
                            if reg.get("note"):
                                st.warning(reg["note"])
                        else:
                            st.warning(reg.get("message"))

                # 发表偏倚
                st.markdown("#### 发表偏倚与小样本效应")
                pb1, pb2 = st.columns([3, 2])
                with pb1:
                    if st.button("运行偏倚检验"):
                        analyses = st.session_state.setdefault("_analyses", {})
                        analyses["egger"] = stats.egger_test(yi, sei, alpha=alpha)
                        analyses["begg"] = stats.begg_test(yi, sei)
                        analyses["trim_fill"] = stats.trim_and_fill(yi, sei, method=tau_method)
                        analyses["pet_peese"] = stats.pet_peese(yi, sei)
                        analyses["fail_safe"] = stats.fail_safe_n(yi, sei)
                        st.session_state["_analyses"] = analyses
                    an = st.session_state.get("_analyses", {})
                    if an.get("egger"):
                        eg = an["egger"]
                        if eg.get("ok"):
                            st.write(f"**Egger 检验**：截距 = {fmt(eg['intercept'])}，"
                                     f"t = {fmt(eg['t'], 2)}，P = {fmt(eg['p'], 4)}")
                            if eg.get("suggest_bias"):
                                st.warning("Egger 检验提示存在小样本效应，"
                                           "需结合漏斗图与 trim-and-fill 谨慎解读")
                            if eg.get("message"):
                                st.caption(eg["message"])
                        else:
                            st.caption(eg.get("message"))
                        bg = an.get("begg", {})
                        if bg.get("ok"):
                            st.write(f"**Begg 检验**：Kendall τ = {fmt(bg['kendall_tau'])}, "
                                     f"z = {fmt(bg['z'], 2)}, P = {fmt(bg['p'], 4)}")
                        tf = an.get("trim_fill", {})
                        if tf.get("ok"):
                            st.write(f"**trim-and-fill**：估计缺失 {tf['missing_estimated']} 项，"
                                     f"校正前 {fmt(tf['estimate_original'])} → "
                                     f"校正后 {fmt(tf['estimate_adjusted'])}")
                        pp = an.get("pet_peese", {})
                        if pp.get("ok"):
                            st.write(f"**PET-PEESE**：采用 {pp['selected']}，"
                                     f"校正效应 {fmt(pp['effect'])}（P = {fmt(pp['p'], 4)}）")
                        fs = an.get("fail_safe", {})
                        if fs.get("ok"):
                            st.write(f"**失安全数**：{fmt(fs['nfs'], 0)}"
                                     f"（阈值 {fs['threshold']}，"
                                     f"{'稳健' if fs['robust'] else '不够稳健'}）")
                with pb2:
                    funnel = figures.funnel_svg(yi, sei, res, labels=labels)
                    st.html(funnel)
                    st.download_button("下载漏斗图（SVG）", funnel.encode("utf-8"),
                                       file_name="漏斗图.svg", mime="image/svg+xml")

                # R 脚本
                with st.expander("生成 R 复现脚本（metafor / meta）"):
                    r_script = _build_r_script(df, col_te, col_se, col_study, tau_method,
                                               model, hksj, measure, log_scale)
                    st.code(r_script, language="r")
                    st.download_button("下载 R 脚本", r_script.encode("utf-8"),
                                       file_name="meta_analysis.R", mime="text/plain")

    _next_hint(4, "合并完成后，建议接着做偏倚检验与 GRADE 分级。", 5)


# =============================================================================
# ⑥ 偏倚与 GRADE
# =============================================================================
if STEP == 5:
    st.header("偏倚风险评价与证据确定性分级")
    st.caption("用 RoB 2 / ROBINS-I / NOS / QUADAS-2 评偏倚风险，再用 GRADE 定证据强度。")
    with st.expander("这一步的方法学要点", expanded=False):
        st.markdown("""
**偏倚风险工具按研究设计选**：RCT → RoB 2；非随机干预 → ROBINS-I；
观察性 → NOS；诊断准确性 → QUADAS-2。选错工具会使整章评价失效。

**GRADE 起始等级**：随机试验为「高」，观察性研究为「低」，五个域可降 1–2 级，
观察性研究在效应量很大/有剂量反应/混杂方向明确时最多可升 2 级。

**自动建议只是起点**：间接性必须由研究团队判断，程序无法代劳。
        """)


    sub1, sub2 = st.tabs(["偏倚风险（RoB 2 / ROBINS-I / NOS / QUADAS-2）",
                          "GRADE 证据确定性"])

    with sub1:
        tool = st.selectbox("评价工具", ["RoB 2（RCT）", "ROBINS-I（非随机干预）",
                                        "NOS（观察性）", "QUADAS-2（诊断）"],
                            index=0)

        if tool.startswith("RoB 2"):
            domains = quality.ROB2_DOMAINS
            levels = quality.ROB2_LEVELS
        elif tool.startswith("ROBINS-I"):
            domains = quality.ROBINS_DOMAINS
            levels = quality.ROBINS_LEVELS
        elif tool.startswith("QUADAS"):
            domains = quality.QUADAS_DOMAINS
            levels = ["低风险", "高风险", "不明确"]
        else:
            domains = {}
            levels = []

        if domains:
            st.caption("为每项研究逐领域判定。总体判定按工具官方算法自动汇总。")
            studies = [str(s.get("title", ""))[:40] for s in st.session_state.screened[:40]]
            if not studies:
                studies = ["研究1", "研究2"]
            n_row = st.number_input("研究数", 1, 40, min(len(studies), 8))
            default = {d: levels[0] for d in domains}
            rows = []
            for i in range(int(n_row)):
                r = {"研究": studies[i] if i < len(studies) else f"研究{i+1}"}
                for d in domains:
                    r[d] = default[d]
                rows.append(r)
            edited = st.data_editor(pd.DataFrame(rows), width="stretch",
                                    num_rows="fixed", key=f"rob_{tool}")
            if st.button("汇总偏倚风险"):
                summary_rows = []
                for _, row in edited.iterrows():
                    dj = {d: row[d] for d in domains}
                    if tool.startswith("RoB 2"):
                        ov = quality.rob2_overall(dj)
                    elif tool.startswith("ROBINS-I"):
                        ov = quality.robins_overall(dj)
                    else:
                        ov = quality.quadas_overall(dj)
                    summary_rows.append({"研究": row["研究"], **dj,
                                         "总体": ov["overall"]})
                st.session_state["_rob_summary"] = summary_rows
                add_log("偏倚风险评价", f"{tool}，{len(summary_rows)} 项")
                st.dataframe(pd.DataFrame(summary_rows), width="stretch",
                             hide_index=True)

            rs = st.session_state.get("_rob_summary")
            if rs:
                svg = figures.rob_traffic_light_svg(
                    [{"label": r["研究"], "domains": {d: r[d] for d in domains}} for r in rs],
                    domains)
                st.html(svg)
                st.download_button("下载交通灯图（SVG）", svg.encode("utf-8"),
                                   file_name="偏倚风险交通灯图.svg", mime="image/svg+xml")
                tally = pd.Series([r["总体"] for r in rs]).value_counts()
                c = st.columns(max(1, len(tally)))
                for i, (k, v) in enumerate(tally.items()):
                    c[i].metric(k, int(v))
        else:
            st.caption("NOS 为星级量表：选择 ≤4 星、可比性 ≤2 星、结局 ≤3 星，合计 9 星。")
            c1, c2, c3 = st.columns(3)
            sel = c1.slider("选择（0–4）", 0, 4, 3)
            comp = c2.slider("可比性（0–2）", 0, 2, 1)
            outc = c3.slider("结局（0–3）", 0, 3, 2)
            nos = quality.nos_score(sel, comp, outc)
            st.metric("合计星级", f"{nos['total']} / {nos['max']}", nos["quality"])
            st.caption(nos["note"])

    with sub2:
        st.caption("GRADE 分级：RCT 起始为「高」，观察性起始为「低」；"
                   "五个降级域各可降 1–2 级，观察性研究最多可升 2 级。")
        g1, g2 = st.columns([2, 3])
        with g1:
            design = st.radio("证据来源", ["rct", "observational"], horizontal=True,
                              format_func=lambda x: "随机试验" if x == "rct" else "观察性研究")
            rob_lvl = st.selectbox("总体偏倚风险", ["低风险", "有一定风险", "中等风险",
                                                  "高风险", "严重风险"], index=1)
            auto = st.button("由当前主分析自动建议降级", width="stretch")
        with g2:
            st.caption("自动建议依据：I² 与预测区间 → 不一致性；CI 是否跨无效线 → 不精确性；"
                       "Egger P<0.10 且 k≥10 → 发表偏倚。间接性仍需人工判断。")
            res = st.session_state.get("_res")
            an = st.session_state.get("_analyses", {})
            if auto and res:
                g = quality.auto_grade_from_results(res, an.get("egger"),
                                                    design=design, rob_level=rob_lvl)
                st.session_state["_grade"] = g
                st.session_state["_grade_auto"] = g.get("auto_reasons", {})
            gauto = st.session_state.get("_grade_auto", {})
            d1 = st.number_input("偏倚风险降级", 0, 2, int(gauto.get("risk_of_bias", 0)))
            d2 = st.number_input("不一致性降级", 0, 2, int(gauto.get("inconsistency", 0)))
            d3 = st.number_input("间接性降级", 0, 2, int(gauto.get("indirectness", 0)))
            d4 = st.number_input("不精确性降级", 0, 2, int(gauto.get("imprecision", 0)))
            d5 = st.number_input("发表偏倚降级", 0, 2, int(gauto.get("publication_bias", 0)))
            up1 = st.checkbox("效应量很大（+1）", disabled=(design == "rct"))
            up2 = st.checkbox("存在剂量反应（+1）", disabled=(design == "rct"))
            up3 = st.checkbox("混杂会削弱观测效应（+1）", disabled=(design == "rct"))

        grade = quality.grade_certainty(design=design, risk_of_bias=d1, inconsistency=d2,
                                        indirectness=d3, imprecision=d4,
                                        publication_bias=d5, large_effect=up1,
                                        dose_response=up2, plausible_confounding=up3)
        st.session_state["_grade"] = grade
        gc1, gc2 = st.columns([1, 3])
        gc1.metric("证据确定性", grade["level"], grade["symbol"])
        gc2.write(grade["explanation"])
        st.info(figures.grade_sentence(grade))

    _next_hint(5, "完成偏倚与 GRADE 评价后，进入「报告与存档」生成流程图与成文段落。", 6)


# =============================================================================
# ⑦ 报告与存档
# =============================================================================
if STEP == 6:
    st.header("报告、流程图与导出")
    st.caption("生成 PRISMA 流程图、方法学段落、质量自检与存档。")
    with st.expander("这一步的方法学要点", expanded=False):
        st.markdown("""
**计数闭合**：去重后 = 纳入 + 排除 + 待定。归档的排除文献仍计入排除总数，
保证流程图数字能对上。

**段落草稿**：方法学与结果段落的数字全部来自实际计算，可直接引用后润色。
**PRISMA 自检**：24 个条目逐项检查，缺失项会明确指出该补什么。
        """)


    # ---- PRISMA 计数 ----
    papers = st.session_state.papers
    screened = st.session_state.screened
    archived = st.session_state.archived
    dst = st.session_state.dedup_stats or {}

    included = sum(1 for s in screened if s.get("final_decision") == "纳入")
    excluded_ta = sum(1 for s in (screened + archived) if s.get("final_decision") == "排除")
    counts = {
        "db_records": dst.get("input", len(papers)),
        "other_sources": sum(1 for p in papers if p.get("source_db") not in ("PubMed", None)),
        "duplicates": dst.get("removed", 0),
        "screened": dst.get("output", len(screened) + len(archived)),
        "excluded_title_abstract": excluded_ta,
        "reports_sought": included + sum(1 for s in screened if s.get("final_decision") == "待定"),
        "reports_not_retrieved": 0,
        "assessed_fulltext": included + sum(1 for s in screened if s.get("final_decision") == "待定"),
        "excluded_fulltext": 0,
        "included_studies": included,
        "included_reports": included,
    }

    st.subheader("PRISMA 2020 流程图")
    flow = figures.prisma_flow_svg(counts)
    st.html(flow)
    st.download_button("下载流程图（SVG 矢量，可直接插入论文）", flow.encode("utf-8"),
                       file_name="PRISMA流程图.svg", mime="image/svg+xml")

    with st.expander("流程图计数明细（用于核对与仲裁）", expanded=False):
        st.json(counts)
        st.caption("说明：归档的排除文献仍计入「排除」总数，保证去重后数量 = 纳入 + 排除 + 待定。")

    # ---- 排除原因分布 ----
    if archived or screened:
        reasons = []
        for s in screened + archived:
            if s.get("final_decision") == "排除":
                reasons.append(s.get("exclude_reason") or "未填写")
        if reasons:
            st.subheader("排除原因分布（PRISMA 16b）")
            vc = pd.Series(reasons).value_counts()
            st.dataframe(vc.rename_axis("排除原因").reset_index(name="篇数"),
                         width="stretch", hide_index=True)

    # ---- 方法学段落 ----
    res = st.session_state.get("_res")
    an = st.session_state.get("_analyses", {})
    grade = st.session_state.get("_grade")
    if res:
        st.subheader("方法学与结果段落草稿")
        para = figures.methods_paragraph(st.session_state.project, res, an)
        st.markdown(para)
        if grade:
            st.markdown(figures.grade_sentence(grade))

        # ---- PRISMA 自检 ----
        st.subheader("PRISMA 2020 条目自检")
        checks = aiassist.prisma_self_check(st.session_state.project, res, {
            "measure": st.session_state.get("_meta_measure"),
            "sensitivity": st.session_state.get("_loo") or st.session_state.get("_cum"),
            "egger": an.get("egger"), "grade": grade,
        })
        chk_df = pd.DataFrame(checks)
        n_miss = int((chk_df["状态"] == "缺失").sum())
        st.metric("缺失条目", n_miss, f"共 {len(chk_df)} 条已检查")
        st.dataframe(chk_df, width="stretch", hide_index=True, height=300)

        # ---- 讨论草稿 ----
        with st.expander("生成讨论/结论草稿（AI，仅用真实数字）"):
            st.caption("所有数值由程序传入，模型只负责组织语言；生成后务必人工修改。")
            if st.button("生成讨论草稿"):
                if not api_key:
                    st.warning("需要 API Key")
                else:
                    with st.spinner("撰写中…"):
                        txt = aiassist.draft_conclusion(
                            api_key, res, grade, an,
                            context=st.session_state.project.get("pico", ""),
                            model=ai_model, base_url=ai_base)
                    st.session_state["_discussion"] = txt
            if st.session_state.get("_discussion"):
                st.markdown(st.session_state["_discussion"])

        # ---- 完整 HTML 报告 ----
        st.subheader("导出完整报告")
        if st.button("生成 HTML 报告", type="primary"):
            html = _build_html_report(st.session_state.project, res, an, grade,
                                      counts, figures, st.session_state.logs)
            st.session_state["_report_html"] = html
            st.success("报告已生成")
        if st.session_state.get("_report_html"):
            st.download_button("下载 HTML 报告", st.session_state["_report_html"].encode("utf-8"),
                               file_name="Meta分析报告.html", mime="text/html")
    else:
        st.info("请先完成「⑤ 统计合成」，再生成报告")

    # ---- 全数据导出 ----
    st.subheader("全数据导出")
    sheets = {}
    if st.session_state.papers:
        sheets["检索记录"] = pd.DataFrame(st.session_state.papers)
    if st.session_state.screened:
        sheets["筛选结果"] = pd.DataFrame(st.session_state.screened)
    if st.session_state.archived:
        sheets["归档排除"] = pd.DataFrame(st.session_state.archived)
    if st.session_state.meta_data is not None:
        sheets["分析数据"] = st.session_state.meta_data
    if res:
        sheets["主分析"] = pd.DataFrame([{k: v for k, v in res.items()
                                        if not isinstance(v, (list, dict))}])
    if an.get("egger"):
        sheets["偏倚检验"] = pd.DataFrame([{k: v for k, v in an["egger"].items()
                                          if not isinstance(v, (list, dict))}])
    if st.session_state.logs:
        sheets["操作日志"] = pd.DataFrame(st.session_state.logs)
    if sheets:
        st.download_button("下载全部数据（Excel 多表）",
                           xlsx_io.multi_sheet_xlsx(sheets),
                           file_name="MetaMate全部数据.xlsx", mime=xlsx_io.XLSX_MIME)
    else:
        st.caption("暂无可导出数据")

    # ---------- 项目存档（多用户环境下的进度保存）----------
    st.markdown("---")
    st.subheader("项目存档（保存 / 继续）")
    st.markdown(workspace.PRIVACY_NOTE)
    st.caption(f"当前会话标识：{workspace.session_fingerprint(WS_ID)}　"
               "（仅用于区分会话，不含个人信息）")

    ar1, ar2 = st.columns(2)
    with ar1:
        if st.button("打包当前项目（ZIP）", width="stretch"):
            state = {
                "project": st.session_state.project,
                "papers": st.session_state.papers,
                "screened": st.session_state.screened,
                "archived": st.session_state.archived,
                "logs": st.session_state.logs,
                "strategies": st.session_state.strategies,
                "dedup_stats": st.session_state.dedup_stats,
                "meta_data": st.session_state.meta_data,
                "dta_data": st.session_state.dta_data,
            }
            st.session_state["_bundle"] = workspace.export_bundle(state)
            st.success("打包完成，点击下方按钮下载")
        if st.session_state.get("_bundle"):
            st.download_button(
                "下载项目包（ZIP）", st.session_state["_bundle"],
                file_name=f"MetaMate项目_{datetime.date.today().isoformat()}.zip",
                mime="application/zip", width="stretch")
            st.caption("含 project.json（完整存档）+ 各环节 CSV，可交给合作者或换设备继续。")

    with ar2:
        restore = st.file_uploader("导入项目存档（project.json 或项目 ZIP）",
                                   type=["json", "zip"], key="restore_up")
        if restore is not None and st.button("载入并覆盖当前项目", width="stretch"):
            raw = restore.getvalue()
            payload = raw
            if raw[:2] == b"PK":
                import zipfile
                try:
                    with zipfile.ZipFile(io.BytesIO(raw)) as z:
                        inner = [n for n in z.namelist() if n.endswith("project.json")]
                        if not inner:
                            st.error("这个 ZIP 里没有 project.json，请确认是本工具导出的项目包")
                            payload = None
                        else:
                            payload = z.read(inner[0])
                except Exception as e:
                    st.error(f"ZIP 读取失败：{e}")
                    payload = None
            if payload:
                res_imp = workspace.import_project(payload)
                if not res_imp["ok"]:
                    st.error(res_imp["error"])
                else:
                    for key, value in res_imp["data"].items():
                        st.session_state[key] = value
                    add_log("导入项目存档", f"原导出时间 {res_imp.get('exported_at','')}")
                    st.success(f"已载入项目（原导出时间：{res_imp.get('exported_at','未知')}）")
                    st.rerun()

    with st.expander("会话与数据隔离说明"):
        st.markdown("""
**每位访问者互相看不到对方的数据。** 具体机制：

1. 检索记录、筛选结果、分析数据都存在各自浏览器的会话里，随会话结束释放；
2. 临时文件（CSV、R 脚本、图表）写入按会话 ID 隔离的独立目录，同名文件不会互相覆盖；
3. 上传文件的解析缓存以「文件内容哈希」为键，不同人上传同名但内容不同的文件不会命中同一份缓存；
4. 平台不会把任何人的数据写进公共位置，也不会跨会话复用。

**关于进度保存**：会话数据默认随页面关闭释放，这是出于隐私与隔离的考虑。
下面的「项目码」与「浏览器自动保存」可以在不牺牲隔离的前提下把进度留住。
""")

    # ---------- 项目码：最低成本的恢复方式 ----------
    st.markdown("#### 项目码（复制一段文字即可保存进度）")
    st.caption(
        "把当前进度压缩成一段短码。复制保存到记事本 / 微信文件传输助手，"
        "下次粘贴回来就能接着做。换电脑、清理浏览器后也能用。"
    )

    _snap_state = {
        "project": st.session_state.project,
        "papers": st.session_state.papers,
        "screened": st.session_state.screened,
        "archived": st.session_state.archived,
        "logs": st.session_state.logs,
        "strategies": st.session_state.strategies,
        "dedup_stats": st.session_state.dedup_stats,
        "meta_data": st.session_state.meta_data,
        "dta_data": st.session_state.dta_data,
    }

    pc1, pc2 = st.columns(2)
    with pc1:
        if st.button("生成项目码", width="stretch", key="gen_code"):
            snap = persistence.build_snapshot(_snap_state)
            slim, notes = persistence.shrink_for_storage(snap)
            code = persistence.encode_project_code(slim)
            st.session_state["_proj_code"] = code
            st.session_state["_proj_code_notes"] = notes
            st.session_state["_proj_code_desc"] = persistence.describe_snapshot(slim)
            add_log("生成项目码", f"{len(code)} 字符")
        if st.session_state.get("_proj_code"):
            st.code(st.session_state["_proj_code"], language=None)
            st.caption(f"内容：{st.session_state.get('_proj_code_desc','')}")
            st.caption(f"长度 {len(st.session_state['_proj_code'])} 字符，"
                       "请完整复制（含开头的 MM1-）")
            for _n in st.session_state.get("_proj_code_notes", []):
                st.warning(_n, icon="✂️")

    with pc2:
        code_in = st.text_area("粘贴项目码以恢复", height=110,
                               placeholder="MM1-eJxV...（粘贴后点下方按钮）",
                               key="code_input")
        if st.button("从项目码恢复", width="stretch", key="restore_code"):
            if not code_in.strip():
                st.warning("请先粘贴项目码")
            else:
                dec = persistence.decode_project_code(code_in)
                if not dec["ok"]:
                    st.error(dec["error"])
                else:
                    data = persistence.snapshot_to_state(dec["snapshot"])
                    for k, v in data.items():
                        st.session_state[k] = v
                    add_log("从项目码恢复",
                            f"{dec['snapshot'].get('saved_at','')}")
                    st.success("已恢复：" +
                               persistence.describe_snapshot(dec["snapshot"]))
                    st.rerun()

    # ---------- 浏览器自动保存 ----------
    st.markdown("#### 浏览器自动保存（无需手动操作）")
    st.caption(
        "把进度存进你自己的浏览器里。下次在同一浏览器打开本页面时会自动提示恢复。"
        "数据只存在你的电脑上，不会上传到服务器。"
    )

    ls1, ls2 = st.columns(2)
    with ls1:
        if st.button("立即存到本浏览器", width="stretch", key="ls_save"):
            snap = persistence.build_snapshot(_snap_state, note="自动保存")
            slim, notes = persistence.shrink_for_storage(snap)
            code = persistence.encode_project_code(slim)
            st.session_state["_ls_code"] = code
            st.session_state["_ls_notes"] = notes
            st.session_state["_ls_desc"] = persistence.describe_snapshot(slim)
        if st.session_state.get("_ls_code"):
            # 该脚本只读写本浏览器的 localStorage，不发起任何网络请求
            st.html(
                persistence.localstorage_save_html(st.session_state["_ls_code"]),
                unsafe_allow_javascript=True)
            st.caption(f"已存入：{st.session_state.get('_ls_desc','')}")
            for _n in st.session_state.get("_ls_notes", []):
                st.warning(_n, icon="✂️")

    with ls2:
        st.markdown("**从本浏览器读取上次保存**")
        st.html(persistence.localstorage_load_html(), unsafe_allow_javascript=True)
        st.caption("上面的框里若出现 MM1- 开头的文字，复制到左侧「粘贴项目码」即可恢复；"
                   "为空说明本浏览器此前没有保存过。")

    st.markdown("---")
    st.markdown("#### 三种方式怎么选")
    st.dataframe(pd.DataFrame([
        {"方式": "浏览器自动保存", "操作成本": "点一次按钮", "能带走的场景": "同一台电脑同一浏览器",
         "容量": "约 4MB，超大项目会自动精简"},
        {"方式": "项目码", "操作成本": "复制粘贴一段文字", "能带走的场景": "任意设备、任意浏览器",
         "容量": "同上，适合跨设备"},
        {"方式": "ZIP 存档", "操作成本": "下载文件", "能带走的场景": "长期归档、交给合作者",
         "容量": "无限制，含全部 CSV"},
    ]), width="stretch", hide_index=True)

    st.caption("⚠️ 项目码与存档包含文献题录与筛选记录，属于研究过程数据，"
               "请勿公开发送或上传到公共位置。")

    _next_hint(6, "完成后可继续查看方法学参考，或打包项目存档带走进度。", 7)
    st.caption(f"临时目录占用：{workspace.workspace_stats()['count']} 个会话，"
               f"约 {workspace.workspace_stats()['size_mb']} MB（超期自动清理）")



# =============================================================================
# ⑧ 方法学参考
# =============================================================================
if STEP == 7:
    st.header("方法学参考与文献库")
    st.caption("方法学要点速查，以及可供引用的高被引 Meta 分析文献。")
    with st.expander("这一步的方法学要点", expanded=False):
        st.markdown("""
这里的内容服务于写作与自查，不影响分析流程。

**文献库的用法**：按学科方向筛选，找同类研究的高被引文献作为参照——
既可用于引言论证"该主题已有大量原始研究"，也可用于讨论中对比本研究的效应量是否一致。
每条记录带真实 DOI 与 PMID，可直接引用或溯源。
        """)

    ref_tabs = st.tabs(["📖 方法学速查", "📚 文献库"])

    # ================= 页签一：方法学速查 =================
    with ref_tabs[0]:
        st.markdown("#### 支持的证据合成形式")
        st.dataframe(pd.DataFrame([
            {"分析形式": "干预性 · 二分类", "效应量": "OR / RR / RD", "适用场景": "RCT、队列的比较干预效果"},
            {"分析形式": "干预性 · 连续型", "效应量": "MD / SMD(Hedges g)", "适用场景": "量表、实验室指标"},
            {"分析形式": "单组率", "效应量": "logit / Freeman-Tukey", "适用场景": "患病率、单臂试验缓解率"},
            {"分析形式": "相关系数", "效应量": "Fisher z", "适用场景": "关联强度、心理测量"},
            {"分析形式": "生存分析", "效应量": "HR（log 尺度）", "适用场景": "肿瘤、心血管结局"},
            {"分析形式": "剂量反应", "效应量": "每单位剂量斜率", "适用场景": "营养、药物剂量梯度"},
            {"分析形式": "诊断准确性", "效应量": "敏感度/特异度双变量", "适用场景": "诊断试验、筛查工具"},
            {"分析形式": "网状（间接比较）", "效应量": "Bucher 法", "适用场景": "无直接头对头证据"},
            {"分析形式": "伞状综述", "效应量": "引用已有 SR/MA", "适用场景": "同一主题多结局汇总"},
        ]), width="stretch", hide_index=True)

        st.markdown("#### 方法学自检器")
        st.caption("填入当前分析的实际情况，系统按方法学要求给出针对性检查项。"
                   "检查规则来自高被引方法学文献中的共识做法。")

        _cur_res = st.session_state.get("_res") or {}
        _cur_k = int(_cur_res.get("k") or 0)
        _cur_i2 = float(_cur_res.get("I2") or 0) * 100
        _has_pi = _cur_res.get("pi_low") is not None and \
            _cur_res.get("pi_low") == _cur_res.get("pi_low")
        _has_hksj = bool(_cur_res.get("hksj"))

        _c1, _c2, _c3 = st.columns(3)
        with _c1:
            _k = st.number_input("纳入研究数", 1, 500, _cur_k or 5, key="chk_k")
        with _c2:
            _i2 = st.number_input("I²（%）", 0, 100, int(_cur_i2), key="chk_i2")
        with _c3:
            _model = st.selectbox("τ² 估计器", ["REML", "DL", "PM", "SJ", "HS", "HE"],
                                  index=0, key="chk_tau")

        _c4, _c5 = st.columns(2)
        with _c4:
            _pi = st.checkbox("已报告预测区间", value=_has_pi, key="chk_pi")
        with _c5:
            _hksj = st.checkbox("已启用 HKSJ 校正", value=_has_hksj or _k < 5,
                                key="chk_hksj")

        _checks = []

        def _add(level, item, why, where):
            _checks.append({"级别": level, "检查项": item,
                            "为什么": why, "在哪里做": where})

        # ---- 必做项：违反会直接影响结论可靠性 ----
        if _k < 10:
            _add("必做", "发表偏倚检验不能只报「阴性」",
                 f"当前仅 {_k} 项研究。Egger / Begg 检验在研究数 <10 时功效极低，"
                 "检不出偏倚不等于没有偏倚",
                 "第 5 步 → 发表偏倚，并在局限性中说明检验功效不足")
        if _k < 5 and not _hksj:
            _add("必做", "启用 HKSJ 校正",
                 "研究数少时，随机效应模型的置信区间往往过窄，"
                 "用正态近似会导致假阳性",
                 "第 5 步 → 分析设置 → 勾选「HKSJ 校正」")
        if _k < 5 and _model == "DL":
            _add("必做", "改用 REML 估计器",
                 "DL 估计器在小样本下低估 τ²，配合正态近似会进一步放大假阳性",
                 "第 5 步 → τ² 估计方法 → 选 REML")
        if _i2 >= 50 and not _pi:
            _add("必做", "必须报告 95% 预测区间",
                 f"I² = {_i2:.0f}% 属较大异质性。I² 只说明「差异有多大」，"
                 "预测区间才回答「下一个研究可能落在什么范围」，"
                 "高被引方法学文献已明确主张常规报告",
                 "第 5 步 → 主分析结果自动给出；报告中需引用")
        if _k >= 3 and _i2 >= 75:
            _add("必做", "解释异质性来源，不能只报统计量",
                 "I² ≥75% 意味着研究间差异很大，只报数值而不分析来源，"
                 "读者无法判断结果能否外推",
                 "第 5 步 → 亚组分析 / Meta 回归；讨论中说明临床与方法学异质性来源")

        # ---- 建议项：提升报告质量 ----
        if _k >= 10:
            _add("建议", "发表偏倚用两种方法交叉验证",
                 "Egger 与 Begg 的检验假设不同，结论不一致时应结合漏斗图与 "
                 "trim-and-fill 判断",
                 "第 5 步 → 发表偏倚（可一次跑完五项）")
        if _i2 >= 30:
            _add("建议", "做留一法敏感性分析",
                 "高异质性下需确认结论是否被个别研究驱动",
                 "第 5 步 → 敏感性分析 → 留一法")
        _add("建议", "报告 τ² 的估计方法",
             "不同估计器在小样本下结论可能不同，读者需要知道你用了哪种",
             "第 7 步 → 方法学段落已自动包含；也可用「多估计器对照」验证稳健性")
        _add("建议", "用 GRADE 明确证据确定性",
             "只报合并效应量而不给证据等级，读者无法判断结论强度",
             "第 6 步 → GRADE 证据确定性")
        _add("建议", "声明筛选是否双人独立完成",
             "Cochrane 要求至少两名评价者独立筛选，这是方法学质量的硬性指标",
             "侧边栏 → 注册与合规 → 筛选方式说明")

        # ---- 注意项：易被忽略但审稿人会问 ----
        if _k < 3:
            _add("注意", "考虑只做叙述性综合",
                 f"仅 {_k} 项研究时，合并结果的统计意义有限；"
                 "Cochrane 建议研究数过少时慎做 Meta 分析",
                 "可保留合并结果，但需在局限性中明确说明")
        _add("注意", "区分统计学意义与临床意义",
             "CI 不跨无效线只说明「有效应」，不代表效应大到有临床价值",
             "第 7 步 → 讨论草稿；人工修改时保留这一区分")
        _add("注意", "检索式与日期必须可复现",
             "PRISMA-S 要求完整报告检索策略，否则无法复现",
             "第 1 步 → 检索留痕；第 7 步 → 方法学段落")

        if _checks:
            _df_chk = pd.DataFrame(_checks)
            _order = {"必做": 0, "建议": 1, "注意": 2}
            _df_chk["_o"] = _df_chk["级别"].map(_order)
            _df_chk = _df_chk.sort_values("_o").drop(columns=["_o"])
            _n_must = int((_df_chk["级别"] == "必做").sum())
            _n_sug = int((_df_chk["级别"] == "建议").sum())
            _n_note = int((_df_chk["级别"] == "注意").sum())
            _m1, _m2, _m3 = st.columns(3)
            _m1.metric("必做", _n_must)
            _m2.metric("建议", _n_sug)
            _m3.metric("注意", _n_note)
            st.dataframe(_df_chk, width="stretch", hide_index=True, height=min(560, 60 + 46 * len(_df_chk)))
            st.caption("「必做」项未完成时，结论的可靠性会受实质影响；"
                       "「建议」项影响报告质量评分；「注意」项是审稿常见质疑点。")

        st.markdown("#### 报告清单速查")
        _c1, _c2 = st.columns(2)
        with _c1:
            st.markdown("""
**PRISMA 2020 必报项（摘录）**

- 方案注册号与修订说明
- 完整检索式（含数据库、日期、限定）
- 去重与筛选流程（含各阶段剔除数与理由）
- 效应量指标定义与选择依据
- 合成方法：模型、τ² 估计器、软件版本
- 异质性评估方式与结果（I²、τ²、预测区间）
- 敏感性分析与亚组分析
- 报告偏倚评估方法与结果
- 证据确定性分级（GRADE）
""")
        with _c2:
            st.markdown("""
**Cochrane 关键要求**

- 筛选由至少两名评价者独立完成
- 数据提取双人核对
- 检索策略由信息专家参与制定
- 研究数过少时慎做 Meta 分析，可只做叙述性综合
- 异质性不能只看统计量，需判断临床与方法学来源
- 结论须区分统计学意义与临床意义
""")

        st.markdown("#### AI 使用的合规边界")
        st.info(
            "Cochrane 明确要求筛选与数据提取由人类评价者完成。AI 可用于优先级排序与预筛，"
            "但不能替代人工判断。生成式模型不擅长准确抄录数字，**所有数值必须由人工录入"
            "或结构化解析获得**。本工具的 AI 仅输出三分类建议，不参与任何数值生成。",
            icon="⚖️")

    # ================= 页签二：文献库 =================
    with ref_tabs[1]:
        st.markdown(
            "收录临床医学各方向与中医学各方向的 Meta 分析文献，"
            "按**被引次数降序**排列，可核查每条记录的 DOI 与 PMID。")

        # 文献库加载与合并只做一次，之后复用（原来每次渲染都重读 CSV + 去重，是主要卡顿源）
        def _build_lib_cached():
            _lit_paths = [
                os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "methodology_literature.csv"),
                os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "evidence_library.csv"),
            ]
            _frames = []
            for _p in _lit_paths:
                if os.path.exists(_p):
                    try:
                        _frames.append(pd.read_csv(_p))
                    except Exception:
                        pass
            if not _frames:
                return None
            _norm = []
            for _f in _frames:
                _d = _f.copy()
                _map = {}
                if "category" in _d.columns and "topic" not in _d.columns:
                    _map["category"] = "topic"
                if "group" in _d.columns:
                    _map["group"] = "方向"
                if _map:
                    _d = _d.rename(columns=_map)
                keep = [c for c in ("方向", "topic", "title", "journal", "year",
                                    "cited", "doi", "pmid") if c in _d.columns]
                _d = _d[keep]
                for c in ("方向", "topic", "title", "journal", "year", "cited",
                          "doi", "pmid"):
                    if c not in _d.columns:
                        _d[c] = "" if c != "cited" else 0
                _norm.append(_d)
            _lib = pd.concat(_norm, ignore_index=True, sort=False)
            _lib["cited"] = pd.to_numeric(_lib["cited"], errors="coerce").fillna(0).astype(int)
            _lib["_k"] = _lib["pmid"].astype(str).str.strip()
            _lib.loc[_lib["_k"].isin(["", "nan"]), "_k"] = \
                _lib["doi"].astype(str).str.strip().str.lower()
            _lib.loc[_lib["_k"].isin(["", "nan"]), "_k"] = \
                _lib["title"].astype(str).str.lower()
            _lib = _lib.drop_duplicates("_k").drop(columns=["_k"])
            _lib = _lib.sort_values("cited", ascending=False).reset_index(drop=True)
            # 预先算好小写题名与期刊，筛选时不必反复转换（这是逐行 apply 的开销来源）
            _lib["_title_l"] = _lib["title"].astype(str).str.lower()
            _lib["_journal_l"] = _lib["journal"].astype(str).str.lower()
            return _lib

        if "_lib_cache" not in st.session_state:
            st.session_state["_lib_cache"] = _build_lib_cached()
        lib = st.session_state["_lib_cache"]

        if lib is None or not len(lib):
            st.info("未找到文献库数据。")
        else:

            f1, f2, f3 = st.columns([1.4, 1.4, 1.2])
            with f1:
                _dirs = [d for d in lib["方向"].dropna().unique().tolist() if str(d).strip()]
                _sel_dir = st.multiselect("方向", sorted(_dirs),
                                          default=sorted(_dirs) if _dirs else [])
            with f2:
                _topic_pool = lib[lib["方向"].isin(_sel_dir)] if _sel_dir else lib
                _topics = [t for t in _topic_pool["topic"].dropna().unique().tolist()
                           if str(t).strip()]
                _sel_topic = st.multiselect("专题", sorted(_topics), default=[])
            with f3:
                _min_cited = st.number_input("最低被引", 0, 50000, 0, step=50)

            _kw = st.text_input("关键词（题名/期刊）", placeholder="如 statin、acupuncture、Lancet")
            with st.expander("按期刊筛选"):
                _journals = [j for j in lib["journal"].dropna().unique().tolist()
                             if str(j).strip()]
                _sel_j = st.multiselect("期刊", sorted(_journals)[:300], default=[])

            view = lib
            if _sel_dir:
                view = view[view["方向"].isin(_sel_dir)]
            if _sel_topic:
                view = view[view["topic"].isin(_sel_topic)]
            if _min_cited:
                view = view[view["cited"] >= _min_cited]
            if _kw.strip():
                k = _kw.strip().lower()
                view = view[view["title"].astype(str).str.lower().str.contains(k, na=False)
                            | view["journal"].astype(str).str.lower().str.contains(k, na=False)]
            if _sel_j:
                view = view[view["journal"].isin(_sel_j)]

            m1, m2, m3 = st.columns(3)
            m1.metric("文献库总量", f"{len(lib):,}")
            m2.metric("当前筛选", f"{len(view):,}")
            m3.metric("被引 ≥1000", f"{int((lib['cited'] >= 1000).sum()):,}")

            _show = view[["方向", "topic", "title", "journal", "year",
                          "cited", "doi", "pmid"]].head(500)
            _show = _show.rename(columns={"topic": "专题", "title": "题名",
                                          "journal": "期刊", "year": "年份",
                                          "cited": "被引", "doi": "DOI", "pmid": "PMID"})
            st.dataframe(_show, width="stretch", height=460, hide_index=True)
            st.caption(f"显示前 {min(500, len(view))} 条。"
                       "被引次数来自 Europe PMC 的 citedByCount，随数据库更新会变化。")

            _dl1, _dl2 = st.columns(2)
            _COLS = ["方向", "topic", "title", "journal", "year", "cited", "doi", "pmid"]
            with _dl1:
                # 先点按钮再生成文件：避免每次渲染都做一次 1.7MB 的 CSV 转换
                if st.button("准备筛选结果 CSV", width="stretch", key="prep_view_csv"):
                    st.session_state["_csv_view"] = \
                        view[_COLS].to_csv(index=False).encode("utf-8-sig")
                if st.session_state.get("_csv_view"):
                    st.download_button(
                        "下载筛选结果（CSV）", st.session_state["_csv_view"],
                        file_name="Meta分析文献库_筛选结果.csv", mime="text/csv",
                        width="stretch")
            with _dl2:
                if st.button("准备完整文献库 CSV", width="stretch", key="prep_all_csv"):
                    st.session_state["_csv_all"] = \
                        lib[_COLS].to_csv(index=False).encode("utf-8-sig")
                if st.session_state.get("_csv_all"):
                    st.download_button(
                        "下载完整文献库（CSV）", st.session_state["_csv_all"],
                        file_name="Meta分析文献库_完整.csv", mime="text/csv",
                        width="stretch")

            st.markdown("#### 按方向统计")
            # 统计结果也缓存，避免每帧重算
            if "_lib_stat" not in st.session_state:
                st.session_state["_lib_stat"] = (
                    lib.groupby("方向")
                    .agg(文献数=("title", "size"), 中位被引=("cited", "median"),
                         最高被引=("cited", "max"))
                    .reset_index().sort_values("文献数", ascending=False))
            st.dataframe(st.session_state["_lib_stat"], width="stretch", hide_index=True)

    # 第 8 步末尾同样提供保存进度（与其它步骤一致）
    st.markdown("---")
    _sc1, _sc2 = st.columns([3.4, 1])
    with _sc1:
        st.caption("下一步：可打包项目存档带走，或从顶部步骤条回到任意一步修改。")
    with _sc2:
        if st.button("保存进度", key="save_7", width="stretch"):
            _quick_save(7)
    _code7 = st.session_state.get("_quick_code_7")
    if _code7:
        with st.expander("进度已保存 —— 点开复制这段码", expanded=True):
            st.caption(st.session_state.get("_quick_desc_7", ""))
            st.code(_code7, language=None)
            st.caption("完整复制（含开头 MM1-），下次粘贴到顶部「接着上次做？」即可恢复。")
