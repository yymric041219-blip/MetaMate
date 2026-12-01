
import os
import re
import time
import json
import hashlib
import datetime
import io
import pandas as pd
import streamlit as st
from Bio import Entrez
from openai import OpenAI

# ================= 页面配置 =================
st.set_page_config(
    page_title="MetaMate",
    page_icon="🧪",
    layout="wide",
    initial_sidebar_state="expanded"
)

# ================= 全局配置 =================
DATA_DIR = "meta_project"
os.makedirs(DATA_DIR, exist_ok=True)

ENTREZ_EMAIL = os.getenv("ENTREZ_EMAIL", "your_email@example.com")
Entrez.email = ENTREZ_EMAIL

# ========== AI 配置 ==========
AI_BASE_URL = "https://api.deepseek.com"
AI_MODEL = "deepseek-v4-flash"

# ================= Session State 初始化 =================
if "project" not in st.session_state:
    st.session_state.project = {
        "name": "",
        "pico": "",
        "inclusion": "",
        "exclusion": "",
        "databases": ["PubMed"],
        "search_date": "",
        "search_query": "",
    }

if "papers" not in st.session_state:
    st.session_state.papers = []

if "screened" not in st.session_state:
    st.session_state.screened = []

if "meta_data" not in st.session_state:
    st.session_state.meta_data = None

if "logs" not in st.session_state:
    st.session_state.logs = []

# 被「移除已标记排除」物理删除的论文归档（用于 PRISMA 数字对齐与找回）
if "archived" not in st.session_state:
    st.session_state.archived = []

# ================= 工具函数 =================

# ---------- 颜色区分（纳入/质疑/排除）相关 ----------
def decision_label(v: str) -> str:
    """把 AI/复核决策统一成「纳入 / 排除 / 质疑」三色标签。"""
    v = str(v)
    if "纳入" in v:
        return "🟢 纳入"
    if "排除" in v:
        return "🔴 排除"
    if ("判断" in v) or ("质疑" in v) or ("待定" in v):
        return "🟡 质疑"
    return "⚪ 未判定"

def decision_css(v: str) -> str:
    """返回单元格背景 CSS（绿=纳入，红=排除，黄=质疑）。"""
    v = str(v)
    if "纳入" in v:
        return "background-color:#d4edda;color:#155724;font-weight:600;"
    if "排除" in v:
        return "background-color:#f8d7da;color:#721c3f;font-weight:600;"
    if ("判断" in v) or ("质疑" in v) or ("待定" in v):
        return "background-color:#fff3cd;color:#856404;font-weight:600;"
    return "background-color:#f1f3f5;color:#495057;"

def decision_badge_html(v: str) -> str:
    """返回带底色的 HTML 徽章，用于复核卡片。"""
    style = decision_css(v) or "background-color:#f1f3f5;color:#495057;"
    label = decision_label(v)
    return (
        f'<span style="{style}padding:2px 12px;border-radius:12px;'
        f'display:inline-block;font-size:0.9rem;">{label}</span>'
    )

# ---------- NCBI / 网络请求 限流指数退避重试 ----------
def entrez_request(func, max_retries: int = 5, base_sleep: float = 1.0, **kwargs):
    """对 Entrez.esearch/efetch 等调用做封装：
    命中 429 / 限流 / 超时 / 连接错误时按指数退避自动重试。"""
    last_err = None
    for attempt in range(max_retries):
        try:
            return func(**kwargs)
        except Exception as e:
            last_err = e
            msg = str(e).lower()
            is_rate = any(k in msg for k in
                          ["429", "too many", "rate limit", "ratelimit", "speed limit", "retry-after"])
            is_transient = any(k in msg for k in
                               ["timed out", "timeout", "connection", "temporarily", "reset"])
            if attempt < max_retries - 1 and (is_rate or is_transient):
                wait = base_sleep * (2 ** attempt)
                st.warning(f"NCBI 接口{'限流' if is_rate else '暂时不可用'}，{wait:.0f} 秒后自动重试（第 {attempt + 1}/{max_retries} 次）...")
                time.sleep(wait)
                continue
            raise
    raise last_err


def add_log(action: str, detail: str = ""):
    entry = {
        "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "action": action,
        "detail": detail,
    }
    st.session_state.logs.append(entry)

def normalize_title(title: str) -> str:
    title = title.lower()
    title = re.sub(r"[^\w\s]", "", title)
    title = re.sub(r"\s+", " ", title).strip()
    return title

def deduplicate(papers: list[dict]) -> list[dict]:
    seen_dois = set()
    seen_titles = set()
    unique = []
    for p in papers:
        doi = str(p.get("doi", "")).lower().strip()
        title = normalize_title(p.get("title", ""))
        if doi and doi in seen_dois:
            continue
        if title in seen_titles:
            continue
        if doi:
            seen_dois.add(doi)
        seen_titles.add(title)
        unique.append(p)
    return unique

def search_pubmed(query: str, max_results: int = 200, api_key: str = "") -> list[dict]:
    """检索 PubMed，支持 NCBI API Key；内置 429/限流 指数退避重试；分批拉取确保稳定性。"""
    # NCBI 限速：无 API Key 约 3 次/秒，有 API Key 约 10 次/秒
    req_interval = 0.11 if api_key else 0.34
    common = {}
    if api_key:
        common["api_key"] = api_key

    try:
        # 第一步：esearch 获取 PMID 列表和 WebEnv
        handle = entrez_request(
            Entrez.esearch,
            db="pubmed",
            term=query,
            retmax=min(max_results, 10000),  # 最多取 10000，但受 max_results 限制
            usehistory="y",
            sort="relevance",
            **common,
        )
        results = Entrez.read(handle)
        handle.close()

        total_available = int(results["Count"])
        target_count = min(total_available, max_results)
        webenv = results["WebEnv"]
        query_key = results["QueryKey"]

        st.info(f"PubMed 命中 {total_available} 篇，计划拉取前 {target_count} 篇...")

        # 第二步：efetch 分批拉取详情
        batch_size = 100  # 减小批次，避免超时和限流
        papers = []
        
        # 计算总批次数，用于进度条
        total_batches = max(1, (target_count + batch_size - 1) // batch_size)
        
        progress_bar = st.progress(0)
        status_text = st.empty()

        for i, start in enumerate(range(0, target_count, batch_size)):
            current_batch_size = min(batch_size, target_count - start)
            
            status_text.text(f"正在拉取第 {i+1}/{total_batches} 批文献 ({start+1}-{start+current_batch_size})...")
            
            handle = entrez_request(
                Entrez.efetch,
                db="pubmed",
                rettype="abstract",
                retmode="xml",
                retstart=start,
                retmax=current_batch_size,  # 最后一批可能不足 batch_size
                webenv=webenv,
                query_key=query_key,
                **common,
            )
            records = Entrez.read(handle)
            handle.close()

            batch_papers = []
            for article in records.get("PubmedArticle", []):
                pmid = article["MedlineCitation"]["PMID"]
                art = article["MedlineCitation"]["Article"]

                title = art.get("ArticleTitle", "")
                abstract = ""
                if art.get("Abstract"):
                    for sec in art["Abstract"].get("AbstractText", []):
                        abstract += str(sec) + " "

                authors = []
                if art.get("AuthorList"):
                    for a in art["AuthorList"]:
                        last = a.get("LastName", "")
                        fore = a.get("ForeName", "")
                        if last:
                            authors.append(f"{last} {fore}".strip())

                journal = art.get("Journal", {}).get("Title", "")
                pub_date = ""
                try:
                    pd_obj = article["MedlineCitation"]["Article"]["Journal"]["JournalIssue"]["PubDate"]
                    pub_date = f"{pd_obj.get('Year', '')}-{pd_obj.get('Month', '')}-{pd_obj.get('Day', '')}"
                except Exception:
                    pub_date = ""

                dois = article.get("PubmedData", {}).get("ArticleIdList", [])
                doi = ""
                for d in dois:
                    if d.attributes.get("IdType") == "doi":
                        doi = str(d)
                        break

                batch_papers.append(
                    {
                        "pmid": str(pmid),
                        "title": str(title).strip(),
                        "abstract": abstract.strip(),
                        "authors": "; ".join(authors[:5]),
                        "journal": journal,
                        "pub_date": pub_date,
                        "doi": doi,
                        "ai_decision": "",
                        "decision_reason": "",
                        "exclude_reason": "",
                        "reviewer1": "",
                        "reviewer2": "",
                        "final_decision": "",
                    }
                )
            
            papers.extend(batch_papers)
            
            # 更新进度条
            progress_bar.progress(min(1.0, (i + 1) / total_batches))
            
            # 每批之间休息，避免限流
            if i < total_batches - 1:
                time.sleep(req_interval)

        status_text.empty()
        progress_bar.empty()
        
        st.success(f"成功拉取 {len(papers)} 篇文献详情。")
        return papers

    except Exception as e:
        st.error(f"PubMed 检索失败：{e}")
        return []

def call_ai_api(api_key: str, prompt: str, model: str = "deepseek-chat",
                base_url: str = "https://api.deepseek.com/v1", max_retries: int = 4):
    """通用 AI 调用函数，支持 DeepSeek 和兼容 OpenAI 格式的模型；内置 429/限流 指数退避重试。"""
    if not api_key:
        return None

    last_err = None
    for attempt in range(max_retries):
        try:
            client = OpenAI(api_key=api_key, base_url=base_url)
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "你是一个专业的医学科研助手，擅长系统评价和 Meta 分析。请严格按照用户要求的 JSON 格式输出。"},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.2,
                response_format={"type": "json_object"}  # 强制输出 JSON
            )
            content = resp.choices[0].message.content
            return json.loads(content)
        except Exception as e:
            last_err = e
            msg = str(e).lower()
            is_rate = any(k in msg for k in ["429", "rate limit", "ratelimit", "too many", "quota", "retry-after"])
            if attempt < max_retries - 1:
                wait = (2 ** attempt) * 2  # 2s, 4s, 8s ...
                if is_rate:
                    st.warning(f"AI 接口限流，{wait} 秒后自动重试（第 {attempt + 1}/{max_retries} 次）...")
                time.sleep(wait)
                continue

    st.error(f"AI 调用失败: {str(last_err)}")
    return None

def ai_split_topic(api_key: str, topic: str):
    """AI 智能拆题：输入题目，返回 PICO、纳排标准、检索式"""
    if not api_key:
        st.warning("请先在侧边栏填入 API Key")
        return None
    
    prompt = f"""
    请根据以下研究题目，拆解出标准的 PICO 要素、纳入标准、排除标准以及 PubMed 检索式。
    研究题目：{topic}
    
    请严格以以下 JSON 格式返回，不要包含其他文字：
    {{
        "P": "人群描述",
        "I": "干预措施",
        "C": "对照措施",
        "O": "结局指标",
        "inclusion": "纳入标准（分点列出）",
        "exclusion": "排除标准（分点列出）",
        "search_query": "PubMed 检索式（使用 MeSH 词和自由词组合）"
    }}
    """
    return call_ai_api(api_key, prompt)

def ai_screen_papers(api_key: str, papers: list[dict], inclusion: str, exclusion: str) -> list[dict]:
    """AI 辅助初筛文献"""
    screened = []
    if not api_key:
        st.warning("未检测到 API Key，跳过 AI 筛选，全部标记为需人工判断")
        for p in papers:
            screened.append({**p, "ai_decision": "需人工判断", "decision_reason": "无 API Key"})
        return screened

    progress_bar = st.progress(0)
    status_text = st.empty()
    
    for i, p in enumerate(papers):
        text = f"标题：{p['title']}\n摘要：{p['abstract'][:800]}"
        decision = "需人工判断"
        reason = ""

        try:
            prompt = f"""
            你是一个医学系统评价筛选助手。
            纳入标准：{inclusion}
            排除标准：{exclusion}
            
            请判断以下文献是否可能纳入：
            {text}
            
            请严格以以下 JSON 格式返回：
            {{
                "decision": "可能纳入" 或 "可能排除" 或 "需人工判断",
                "reason": "简短的理由"
            }}
            """
            result = call_ai_api(api_key, prompt)
            if result:
                decision = result.get("decision", "需人工判断")
                reason = result.get("reason", "")
        except Exception as e:
            reason = f"AI 错误: {str(e)}"

        screened.append({**p, "ai_decision": decision, "decision_reason": reason})
        progress_bar.progress((i + 1) / len(papers))
        status_text.text(f"正在筛选第 {i+1}/{len(papers)} 篇文献...")
    
    status_text.empty()
    progress_bar.empty()
    return screened

def generate_r_script(df: pd.DataFrame) -> tuple[str, str]:
    csv_path = os.path.join(DATA_DIR, "meta_data.csv")
    df.to_csv(csv_path, index=False, encoding="utf-8-sig")

    r_path = os.path.join(DATA_DIR, "meta_analysis.R")
    script = """
library(meta)
data <- read.csv("meta_data.csv", header = TRUE)
m <- metagen(TE = TE, seTE = seTE, studlab = Study, data = data, sm = "OR", comb.fixed = FALSE, comb.random = TRUE)
print(m, digits = 3)
pdf("forest_plot.pdf", width = 10, height = 8)
forest(m, leftlabs = c("Study"), rightlabs = c("OR", "95% CI"), print.I2 = TRUE, print.pval.Q = TRUE, fontsize = 10)
dev.off()
cat("森林图已生成\\n")
"""
    with open(r_path, "w", encoding="utf-8") as f:
        f.write(script)
    return csv_path, r_path

# ---------- Excel 导出辅助 ----------
def to_excel_bytes(df: pd.DataFrame, sheet_name: str = "结果") -> bytes:
    """把 DataFrame 写成真正的 xlsx 字节流（内部自带编码，中文不再乱码）。
    故意不包 try/except：openpyxl 缺失时直接报错，绝不静默降级回 CSV。"""
    df = df.loc[:, ~df.columns.duplicated()]
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name=sheet_name)
        ws = writer.sheets[sheet_name]
        for idx, col in enumerate(df.columns):
            try:
                max_len = int(max(df[col].astype(str).map(len).max(), len(str(col)))) + 2
            except Exception:
                max_len = len(str(col)) + 2
            ws.column_dimensions[ws.cell(row=1, column=idx + 1).column_letter].width = min(max_len, 60)
    buffer.seek(0)
    return buffer.getvalue()

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# ---------- PDF 表格解析（结果缓存，避免每次刷新重跑 pdfplumber）----------
@st.cache_data(show_spinner="正在解析 PDF 表格...")
def extract_pdf_tables(file_bytes: bytes):
    import pdfplumber
    tables = []
    with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
        for i, page in enumerate(pdf.pages):
            for t in page.extract_tables():
                if t and len(t) > 1:
                    df_table = pd.DataFrame(t[1:], columns=t[0])
                    df_table["source_page"] = i + 1
                    tables.append(df_table)
    return tables


def generate_prisma_draft(papers: list[dict], screened: list[dict], archived: list[dict] | None = None) -> dict:
    archived = archived or []
    total_retrieved = len(papers)
    # 被物理删除的归档论文仍属于"去重后"的一部分，必须计入，保证删与不删数字都对得上
    unique_after_dedup = len(screened) + len(archived)

    included = sum(1 for s in screened if s.get("final_decision") == "纳入")
    excluded = (
        sum(1 for s in screened if s.get("final_decision") == "排除")
        + len(archived)  # 归档的论文全部按"已排除"计
    )
    pending = sum(1 for s in screened if s.get("final_decision") in ("", "待定", "需人工判断"))

    exclude_reasons = {}
    for s in list(screened) + list(archived):
        reason = s.get("exclude_reason", "") or s.get("ai_decision", "")
        if reason:
            exclude_reasons[reason] = exclude_reasons.get(reason, 0) + 1

    return {
        "检索获得文献数": total_retrieved,
        "去重后文献数": unique_after_dedup,
        "最终纳入": included,
        "最终排除": excluded,
        "待定": pending,
        "已删除归档": len(archived),
        "排除原因分布": exclude_reasons,
    }

# ================= 侧边栏 (Sidebar) =================
with st.sidebar:
    st.title("MetaMate 🧪")
    st.markdown("Meta 分析工作流辅助工具")
    
    # --- API 配置 ---
    st.markdown("### 🔑 API 配置")
    api_key = st.text_input("DeepSeek / OpenAI API Key", type="password", help="请输入你的 API Key，不会保存到服务器")
    st.caption("推荐使用 DeepSeek，性价比高。Key 仅用于本次会话。")

    ncbi_api_key = st.text_input(
        "NCBI API Key（可选）",
        value=os.getenv("NCBI_API_KEY", ""),
        type="password",
        help="强烈建议填写。无 Key 时 PubMed 接口限速约 3 次/秒；有 Key 可提升至 10 次/秒，并配合自动限流重试。申请地址：https://www.ncbi.nlm.nih.gov/account/settings/",
    )
    
    # --- AI 拆题助手 ---
    st.markdown("---")
    st.markdown("### ✨ AI 智能助手")
    auto_topic = st.text_input("输入研究题目", placeholder="例如：他汀类药物对老年人心血管事件的预防作用")
    if st.button("一键拆解题目", type="primary"):
        if auto_topic:
            with st.spinner("AI 正在思考中..."):
                result = ai_split_topic(api_key, auto_topic)
                if result:
                    st.session_state.project["name"] = auto_topic
                    st.session_state.project["pico"] = f"P: {result['P']}\nI: {result['I']}\nC: {result['C']}\nO: {result['O']}"
                    st.session_state.project["inclusion"] = result['inclusion']
                    st.session_state.project["exclusion"] = result['exclusion']
                    st.session_state.project["search_query"] = result['search_query']
                    st.success("拆解成功！已自动填充至主界面。")
                    st.rerun()
                else:
                    st.error("拆解失败，请检查 API Key 是否正确。")
        else:
            st.warning("请输入研究题目")

    # --- 项目基本信息 ---
    st.markdown("---")
    st.markdown("### 📝 项目设置")
    project = st.session_state.project
    project["name"] = st.text_input("项目名称", value=project["name"] or "新建 Meta 分析项目")
    project["pico"] = st.text_area("PICO / 研究问题", value=project["pico"], height=100)
    project["inclusion"] = st.text_area("纳入标准", value=project["inclusion"], height=100)
    project["exclusion"] = st.text_area("排除标准", value=project["exclusion"], height=100)
    
    st.markdown("### 📊 状态概览")
    col1, col2 = st.columns(2)
    col1.metric("检索文献", len(st.session_state.papers))
    col2.metric("已筛选", len(st.session_state.screened))

    st.info("⚠️ AI 输出仅供参考，所有决策需人工复核。")

# ================= 主页面 (Main) =================
st.title(f"📂 {st.session_state.project['name']}")
st.markdown("检索 → 去重 → 初筛 → 数据提取 → 统计复现")

tab1, tab2, tab3, tab4, tab5 = st.tabs(["1. 检索与去重", "2. 文献筛选", "3. 数据提取", "4. 统计复现", "5. 报告与日志"])

# ---------- 1. 检索与去重 ----------
with tab1:
    st.header("PubMed 检索")

    query = st.text_area(
        "检索式",
        value=st.session_state.project.get("search_query")
        or "(pneumonia OR COVID-19) AND (myocarditis OR myocardial injury OR cardiac complications)",
        height=80,
    )
    max_results = st.slider("最大检索数量", 50, 500, 200)

    if st.button("开始检索"):
        with st.spinner("正在检索 PubMed..."):
            papers = search_pubmed(query, max_results=max_results, api_key=ncbi_api_key)
            unique_papers = deduplicate(papers)
            st.session_state.papers = papers
            st.session_state.screened = unique_papers
            st.session_state.project["search_query"] = query
            st.session_state.project["search_date"] = datetime.date.today().isoformat()
            add_log("PubMed 检索", f"检索式：{query[:50]}..., 获得: {len(unique_papers)} 篇")
            st.success(f"检索完成，去重后共 {len(unique_papers)} 篇文献")

    if st.session_state.papers:
        df = pd.DataFrame(st.session_state.papers)
        st.dataframe(df, use_container_width=True)

        st.download_button(
            "下载检索结果（Excel）",
            to_excel_bytes(df, "检索结果"),
            file_name="pubmed_results.xlsx",
            mime=XLSX_MIME,
        )


# ---------- 2. 文献筛选 ----------
with tab2:
    st.header("AI 文献初筛")

    inclusion = st.session_state.project["inclusion"]
    exclusion = st.session_state.project["exclusion"]

    if st.button("开始 AI 初筛"):
        if not st.session_state.papers:
            st.warning("请先完成文献检索")
        else:
            with st.spinner("正在进行 AI 初筛..."):
                screened = ai_screen_papers(
                    api_key,
                    st.session_state.screened or st.session_state.papers,
                    inclusion,
                    exclusion,
                )
                st.session_state.screened = screened
                add_log("AI 初筛", f"共 {len(screened)} 篇")
                st.success(f"初筛完成，共 {len(screened)} 篇")

    if st.session_state.screened:
        df_screen = pd.DataFrame(st.session_state.screened)

        # 颜色区分：AI 初筛结果（纳入=绿 / 排除=红 / 质疑=黄）
        st.subheader("AI 初筛结果颜色区分")
        st.caption("🟢 绿色＝建议纳入  🔴 红色＝建议排除  🟡 黄色＝需人工判断/质疑")

        if "ai_decision" in df_screen.columns:
            _color_cols = ["title", "ai_decision", "decision_reason"]
            _preview = df_screen[[c for c in _color_cols if c in df_screen.columns]].copy()
            if "title" in _preview.columns:
                _preview.insert(0, "编号", range(1, len(_preview) + 1))
                _preview["title"] = _preview["title"].astype(str).str.slice(0, 60)
            _styled = _preview.style.apply(
                lambda col: [decision_css(v) for v in col],
                subset=["ai_decision"],
            )
            st.dataframe(_styled, use_container_width=True, hide_index=True)

            # 三色数量看板
            _vals = df_screen["ai_decision"].astype(str)
            _n_inc = int(_vals.str.contains("纳入").sum())
            _n_exc = int(_vals.str.contains("排除").sum())
            _n_unk = int((_vals.str.contains("判断") | _vals.str.contains("质疑") | _vals.str.contains("待定")).sum())
            _n_none = int((_vals.str.len() == 0).sum())
            _c1, _c2, _c3, _c4 = st.columns(4)
            _c1.metric("🟢 建议纳入", _n_inc)
            _c2.metric("🔴 建议排除", _n_exc)
            _c3.metric("🟡 需人工判断", _n_unk)
            _c4.metric("⚪ 未判定", _n_none)
            st.progress((_n_inc + _n_exc + _n_unk) / max(len(df_screen), 1))


        st.subheader("人工复核表")
        st.markdown(
            "AI 决策仅供参考，请逐条确认纳入/排除/待定，并填写排除原因。"
            "复核表分页显示（每页 20 篇），避免几百篇一次性渲染导致卡顿、刷新回顶。"
        )

        PAGE_SIZE = 20
        total_screen = len(st.session_state.screened)
        total_pages = max(1, (total_screen + PAGE_SIZE - 1) // PAGE_SIZE)

        if "review_page" not in st.session_state:
            st.session_state.review_page = 0
        if st.session_state.review_page > total_pages - 1:
            st.session_state.review_page = total_pages - 1
        if st.session_state.review_page < 0:
            st.session_state.review_page = 0

        _pc1, _pc2, _pc3 = st.columns([1, 2, 1])
        with _pc1:
            if st.button("◀ 上一页", disabled=(st.session_state.review_page <= 0)):
                st.session_state.review_page -= 1
                st.rerun()
        with _pc2:
            st.markdown(
                "<div style='text-align:center;padding-top:8px;'>"
                f"第 <b>{st.session_state.review_page + 1}</b> / {total_pages} 页"
                f"（共 {total_screen} 篇）</div>",
                unsafe_allow_html=True,
            )
        with _pc3:
            if st.button("下一页 ▶", disabled=(st.session_state.review_page >= total_pages - 1)):
                st.session_state.review_page += 1
                st.rerun()

        _start = st.session_state.review_page * PAGE_SIZE
        _end = min(_start + PAGE_SIZE, total_screen)
        # 用 PMID 作为控件唯一标识：删除论文后行号会平移，PMID 不变，勾选不会错位
        for idx in range(_start, _end):
            row = st.session_state.screened[idx]
            _pmid = str(row.get("pmid", idx))
            with st.expander(f"{idx + 1}. {str(row.get('title', ''))[:120]}"):
                st.markdown(f"**标题**：{row.get('title', '')}")
                st.markdown(f"**摘要**：{str(row.get('abstract', ''))[:600]}")
                st.markdown(
                    f"**AI 判断**：{decision_badge_html(row.get('ai_decision', ''))}",
                    unsafe_allow_html=True,
                )
                st.markdown(f"**AI 理由**：{row.get('decision_reason', '')}")

                _opts = ["", "纳入", "排除", "待定"]
                _saved = row.get("final_decision", "") or ""
                _sel_idx = _opts.index(_saved) if _saved in _opts else 0
                final = st.selectbox(
                    "最终决策",
                    _opts,
                    index=_sel_idx,
                    key=f"decision_pmid_{_pmid}",
                )
                exclude_reason = st.text_input(
                    "排除原因",
                    value=row.get("exclude_reason", ""),
                    key=f"exclude_pmid_{_pmid}",
                )

                st.session_state.screened[idx]["final_decision"] = final
                st.session_state.screened[idx]["exclude_reason"] = exclude_reason

        # ---- 把已标记「排除」的论文物理删除并归档 ----
        _n_marked_exc = sum(
            1 for s in st.session_state.screened if s.get("final_decision") == "排除"
        )
        _n_archived = len(st.session_state.archived)
        _rc1, _rc2 = st.columns([3, 1])
        with _rc1:
            st.markdown(
                f"当前标记为 **排除 {_n_marked_exc} 篇**；"
                f"已删除归档 **{_n_archived} 篇**。"
                "删除后即从筛选结果、Excel 导出与 PRISMA「最终纳入」中消失，"
                "但仍计入 PRISMA「最终排除」，数字仍对得上。"
            )
        with _rc2:
            if st.button("移除已标记排除的论文", disabled=(_n_marked_exc == 0), type="secondary"):
                _removed = [
                    s for s in st.session_state.screened
                    if s.get("final_decision") == "排除"
                ]
                st.session_state.archived.extend(_removed)
                st.session_state.screened = [
                    s for s in st.session_state.screened
                    if s.get("final_decision") != "排除"
                ]
                add_log("移除排除论文", f"删除并归档 {len(_removed)} 篇，剩余 {len(st.session_state.screened)} 篇")
                st.success(f"已移除并归档 {len(_removed)} 篇排除论文。")
                st.rerun()

        df_final = pd.DataFrame(st.session_state.screened)
        st.download_button(
            "下载筛选结果（Excel）",
            to_excel_bytes(df_final, "筛选结果"),
            file_name="screened_results.xlsx",
            mime=XLSX_MIME,
        )


# ---------- 3. 数据提取 ----------
with tab3:
    st.header("数据提取")

    st.markdown(
        "建议上传包含以下字段的 CSV：Study, TE, seTE。"
        "TE 为效应量，seTE 为标准误。也可上传 PDF 表格进行初步提取。"
    )

    uploaded = st.file_uploader("上传 meta_data.csv", type=["csv"])

    if uploaded:
        _fid = f"{uploaded.name}:{uploaded.size}"
        if st.session_state.get("_meta_fid") != _fid:
            df_meta = pd.read_csv(uploaded)
            st.session_state.meta_data = df_meta
            st.session_state["_meta_fid"] = _fid
            add_log("数据提取", f"上传 meta_data.csv，共 {len(df_meta)} 行")
        if st.session_state.meta_data is not None:
            st.dataframe(st.session_state.meta_data, use_container_width=True)

    st.subheader("PDF 表格提取")
    pdf_file = st.file_uploader("上传文献 PDF", type=["pdf"])

    if pdf_file:
        _pid = f"{pdf_file.name}:{pdf_file.size}"
        try:
            # 命中缓存则不重跑 pdfplumber（最重的隐藏卡顿源）
            tables = extract_pdf_tables(pdf_file.getvalue())
        except Exception as e:
            st.error(f"PDF 解析失败：{e}")
            tables = None

        if tables:
            st.success(f"共提取到 {len(tables)} 个表格")
            for i, t in enumerate(tables):
                st.markdown(f"**表格 {i + 1}**")
                st.dataframe(t, use_container_width=True)
            if st.session_state.get("_pdf_log_fid") != _pid:
                add_log("PDF 表格提取", f"提取到 {len(tables)} 个表格")
                st.session_state["_pdf_log_fid"] = _pid
        elif tables is not None:
            st.warning("未提取到表格，请检查 PDF 是否为可解析版本。")


# ---------- 4. 统计复现 ----------
with tab4:
    st.header("生成 R Meta 分析脚本")

    if st.session_state.meta_data is not None:
        # 数据没变就不重复生成、不重复记日志
        _dfh = hashlib.md5(
            st.session_state.meta_data.to_csv(index=False).encode("utf-8")
        ).hexdigest()
        if st.session_state.get("_r_gen_hash") != _dfh:
            csv_path, r_path = generate_r_script(st.session_state.meta_data)
            st.session_state["_r_gen_hash"] = _dfh
            st.session_state["_r_paths"] = (csv_path, r_path)
            add_log("统计复现", "已生成 R 脚本和 meta_data.csv")
        csv_path, r_path = st.session_state["_r_paths"]

        st.success("已生成 R 脚本和数据文件")
        st.markdown(f"数据文件：`{csv_path}`")
        st.markdown(f"R 脚本：`{r_path}`")

        with open(r_path, "r", encoding="utf-8") as f:
            st.code(f.read(), language="r")

        st.info(
            "请在 RStudio 中安装 `meta` 包，然后运行该脚本生成森林图。"
            "若纳入研究数量足够，可进一步补充漏斗图、敏感性分析和亚组分析。"
        )
    else:
        st.warning("请先在「数据提取」页面上传 meta_data.csv")


# ---------- 5. 报告与日志 ----------
with tab5:
    st.header("PRISMA 流程图草稿")

    if st.session_state.papers and st.session_state.screened:
        prisma = generate_prisma_draft(
            st.session_state.papers,
            st.session_state.screened,
            st.session_state.archived,
        )
        st.json(prisma, expanded=False)

        st.markdown("### 方法学段落草稿")
        draft = (
            f"本项目检索了 PubMed 数据库，检索式为：{st.session_state.project['search_query'][:100]}...。"
            f"检索日期为 {st.session_state.project['search_date']}。"
            f"共检索到 {prisma['检索获得文献数']} 篇文献，去重后剩余 {prisma['去重后文献数']} 篇。"
            f"经标题/摘要筛选和全文评估后，最终纳入 {prisma['最终纳入']} 篇研究。"
        )
        st.markdown(draft)

        st.markdown("### 操作日志")
        if st.session_state.logs:
            st.dataframe(
                pd.DataFrame(st.session_state.logs),
                use_container_width=True,
            )
        else:
            st.info("暂无操作日志")
    else:
        st.info("请先完成检索和筛选，再生成报告草稿")