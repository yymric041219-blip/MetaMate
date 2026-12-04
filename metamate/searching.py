"""文献检索与去重。

设计要点
--------
* PubMed（Entrez）：分页拉取、限流退避、PubMed 结构化检索语法校验
* Europe PMC / Crossref：开放 API，用于补充与核对（无需 API Key）
* 去重：DOI 归一化 + 题名标准化 + 作者+年份+卷页 三重规则，符合 PRISMA-S
  对"去重过程须可复现"的要求
* 检索策略留痕：记录数据库、检索式、日期、命中数，直接对应 PRISMA-S 条目
"""

from __future__ import annotations

import datetime
import json
import math
import re
import time
import unicodedata
from typing import Callable

import numpy as np

# =============================================================================
# 题名 / DOI 归一化
# =============================================================================
_GREEK = {
    "α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta", "ε": "epsilon",
    "κ": "kappa", "λ": "lambda", "μ": "mu", "π": "pi", "σ": "sigma", "τ": "tau",
    "χ": "chi", "ω": "omega",
}


def normalize_title(title: str) -> str:
    """题名标准化：解码 HTML 实体、去标点、去变音符号、统一空白、转小写。

    比简单正则替换更严格，可显著降低"同一文献不同写法"造成的漏去重。
    """
    if not title:
        return ""
    import html as _html

    s = _html.unescape(str(title))
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    for k, v in _GREEK.items():
        s = s.replace(k, f" {v} ")
    s = s.lower()
    s = re.sub(r"<[^>]+>", " ", s)          # 去除 HTML 标签（PubMed 常见 <i> <sub>）
    s = re.sub(r"\[.*?\]", " ", s)          # 去除方括号内容
    s = s.replace("&", " and ")             # & 与 and 视为等价
    s = re.sub(r"[^0-9a-z\u4e00-\u9fff ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def title_similarity(a: str, b: str) -> float:
    """题名相似度（0–1），用于识别同一文献的不同书写形式。"""
    import difflib

    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def normalize_doi(doi: str) -> str:
    """DOI 归一化：去前缀、去空格、小写。"""
    if not doi:
        return ""
    s = str(doi).strip().lower()
    s = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", s)
    return s.strip().rstrip(".")


def deduplicate(papers: list[dict], title_sim_threshold: float = 0.92) -> tuple[list[dict], dict]:
    """三阶段去重，返回 (去重后列表, 去重统计)。

    阶段 1：DOI 归一化完全匹配（最可靠）
    阶段 2：题名标准化后完全匹配
    阶段 3：题名相似度 ≥ 阈值（默认 0.92）视为同一文献，仅对 ≥20 字符的题名启用，
            避免把 "Editorial"、"Reply" 这类短文误合并
    附加规则：短题名（<25 字符）补充「第一作者 + 年份 + 期刊」比对
    """
    seen_doi: dict[str, int] = {}
    kept_titles: list[str] = []
    seen_meta: dict[str, int] = {}
    unique: list[dict] = []
    stats = {"input": len(papers), "by_doi": 0, "by_title": 0,
             "by_similarity": 0, "by_meta": 0, "output": 0}

    for p in papers:
        doi = normalize_doi(p.get("doi", ""))
        title = normalize_title(p.get("title", ""))
        meta_key = ""
        if 0 < len(title) < 25:
            first_author = str(p.get("authors", "")).split(";")[0].strip().lower()
            year = str(p.get("pub_date", ""))[:4]
            journal = str(p.get("journal", "")).strip().lower()
            if first_author and year and journal:
                meta_key = f"{first_author}|{year}|{journal}"

        if doi and doi in seen_doi:
            stats["by_doi"] += 1
            continue
        if title and title in kept_titles:
            stats["by_title"] += 1
            continue
        if meta_key and meta_key in seen_meta:
            stats["by_meta"] += 1
            continue
        if len(title) >= 20 and any(
            title_similarity(title, t) >= title_sim_threshold for t in kept_titles
        ):
            stats["by_similarity"] += 1
            continue

        if doi:
            seen_doi[doi] = len(unique)
        if title:
            kept_titles.append(title)
        if meta_key:
            seen_meta[meta_key] = len(unique)
        unique.append(p)

    stats["output"] = len(unique)
    stats["removed"] = stats["input"] - stats["output"]
    return unique, stats


# =============================================================================
# PubMed 检索
# =============================================================================
PUBMED_FIELD_TAGS = {
    "tiab": "题名/摘要", "ti": "题名", "ab": "摘要", "mh": "MeSH 主题词",
    "tw": "全文自由词", "au": "作者", "ta": "期刊名", "pt": "出版类型",
    "dp": "出版日期", "la": "语种", "sb": "子集",
}


def validate_pubmed_query(query: str) -> dict:
    """粗检检索式结构：括号配平、布尔运算符使用、字段标签拼写。

    这是"可解释的前置检查"，不替代 PubMed 自身的语法解析，但能在提交前
    拦下最常见的几类输入错误（这类错误在真实使用中占比很高）。
    """
    issues = []
    warnings = []
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "issues": ["检索式为空"], "warnings": []}

    if q.count("(") != q.count(")"):
        issues.append(f"括号不配平：左括号 {q.count('(')} 个，右括号 {q.count(')')} 个")

    # 布尔运算符必须大写（PubMed 对小写 and/or/not 视为普通词）
    for op in ("and", "or", "not"):
        if re.search(rf"(?<![A-Za-z]){op}(?![A-Za-z])", q):
            warnings.append(f"检测到小写 {op}：PubMed 只识别大写的 AND / OR / NOT，小写会被当作普通检索词")

    # 字段标签拼写
    tags = re.findall(r"\[([A-Za-z0-9 /\-]+)\]", q)
    unknown = [t for t in tags if t.lower() not in PUBMED_FIELD_TAGS]
    if unknown:
        warnings.append("以下字段标签未在常用清单中，请核对拼写：" + "、".join(sorted(set(unknown))))

    if not tags and "[" not in q:
        warnings.append("检索式未使用任何字段标签（如 [tiab] / [MeSH]），可能引入大量不相关记录")

    # 过长的裸 OR 串（常见于把同义词全用 OR 连接却忘了加括号）
    if re.search(r"OR\s+\w+\s+OR\s+\w+\s+OR\s+\w+\s+OR", q) and "(" not in q:
        warnings.append("多个 OR 未用括号分组，可能与其他布尔条件错误交叉")

    return {"ok": not issues, "issues": issues, "warnings": warnings}


def search_pubmed(
    query: str,
    max_results: int = 200,
    api_key: str = "",
    email: str = "",
    date_from: str = "",
    date_to: str = "",
    pub_types: list[str] | None = None,
    languages: list[str] | None = None,
    progress: Callable | None = None,
) -> dict:
    """检索 PubMed 并拉取结构化元数据。

    返回 dict：records / total_available / fetched / strategy，便于写入检索留痕。
    """
    from Bio import Entrez

    if email:
        Entrez.email = email

    term = query
    # 检索限定：日期、出版类型、语种（对应 PRISMA-S 对检索限定的透明报告要求）
    limits = []
    if date_from or date_to:
        d1 = f"{date_from}" if date_from else "1900"
        d2 = f"{date_to}" if date_to else "3000"
        limits.append(f'("{d1}"[dp] : "{d2}"[dp])')
    if pub_types:
        pt = " OR ".join(f'"{p}"[pt]' for p in pub_types)
        limits.append(f"({pt})")
    if languages:
        lg = " OR ".join(f'"{l}"[la]' for l in languages)
        limits.append(f"({lg})")
    if limits:
        term = f"({query}) AND " + " AND ".join(limits)

    common = {"api_key": api_key} if api_key else {}
    req_interval = 0.12 if api_key else 0.36
    strategy = {
        "database": "PubMed",
        "query_raw": query,
        "query_executed": term,
        "date_from": date_from, "date_to": date_to,
        "pub_types": pub_types or [], "languages": languages or [],
        "search_date": datetime.date.today().isoformat(),
        "api_key_used": bool(api_key),
    }

    try:
        handle = Entrez.esearch(db="pubmed", term=term, retmax=min(max_results, 10000),
                                usehistory="y", sort="relevance", **common)
        rec = Entrez.read(handle)
        handle.close()
    except Exception as e:
        return {"ok": False, "records": [], "total_available": 0, "fetched": 0,
                "strategy": strategy, "error": f"检索失败：{e}"}

    total = int(rec.get("Count", 0))
    target = min(total, max_results)
    webenv, qkey = rec.get("WebEnv", ""), rec.get("QueryKey", "")
    strategy["total_available"] = total
    records: list[dict] = []
    if target == 0:
        return {"ok": True, "records": [], "total_available": 0, "fetched": 0,
                "strategy": strategy}

    batch = 100
    n_batches = max(1, math.ceil(target / batch))
    for i, start in enumerate(range(0, target, batch)):
        size = min(batch, target - start)
        if progress:
            progress((i) / n_batches, f"正在拉取第 {i+1}/{n_batches} 批（{start+1}–{start+size}）")
        try:
            h = Entrez.efetch(db="pubmed", rettype="abstract", retmode="xml",
                              retstart=start, retmax=size, webenv=webenv,
                              query_key=qkey, **common)
            arts = Entrez.read(h)
            h.close()
        except Exception as e:
            if progress:
                progress((i) / n_batches, f"第 {i+1} 批失败，跳过：{e}")
            time.sleep(2)
            continue

        for art in arts.get("PubmedArticle", []):
            records.append(_parse_pubmed_article(art))
        time.sleep(req_interval)

    if progress:
        progress(1.0, f"完成：共获取 {len(records)} 条记录")
    strategy["fetched"] = len(records)
    return {"ok": True, "records": records, "total_available": total,
            "fetched": len(records), "strategy": strategy}


def _parse_pubmed_article(article: dict) -> dict:
    """把 Entrez 结构解析成统一的扁平记录。"""
    mc = article.get("MedlineCitation", {})
    art = mc.get("Article", {})
    pmid = str(mc.get("PMID", ""))

    title = art.get("ArticleTitle", "")
    title = re.sub(r"<[^>]+>", "", str(title)).strip()

    abstract_parts = []
    if art.get("Abstract"):
        for sec in art["Abstract"].get("AbstractText", []):
            label = ""
            try:
                label = sec.attributes.get("Label", "")
            except Exception:
                label = ""
            txt = re.sub(r"<[^>]+>", "", str(sec)).strip()
            abstract_parts.append(f"{label}: {txt}" if label else txt)
    abstract = " ".join(abstract_parts).strip()

    authors = []
    for a in art.get("AuthorList", []) or []:
        last = a.get("LastName", "")
        fore = a.get("ForeName", "")
        if last:
            authors.append(f"{last} {fore}".strip())
        elif a.get("CollectiveName"):
            authors.append(str(a["CollectiveName"]))

    journal = art.get("Journal", {}).get("Title", "")
    year, month, day = "", "", ""
    try:
        pd_obj = art["Journal"]["JournalIssue"]["PubDate"]
        year = str(pd_obj.get("Year", "") or "")
        month = str(pd_obj.get("Month", "") or "")
        day = str(pd_obj.get("Day", "") or "")
        if not year and pd_obj.get("MedlineDate"):
            year = re.findall(r"\d{4}", str(pd_obj["MedlineDate"]))[0]
    except Exception:
        pass

    doi, pmc = "", ""
    for d in article.get("PubmedData", {}).get("ArticleIdList", []) or []:
        idt = d.attributes.get("IdType", "")
        if idt == "doi":
            doi = str(d)
        elif idt == "pmc":
            pmc = str(d)

    pub_types = [str(x) for x in art.get("PublicationTypeList", []) or []]
    lang = str(art.get("Language", [""])[0]) if art.get("Language") else ""
    mesh = []
    for mh in mc.get("MeshHeadingList", []) or []:
        try:
            mesh.append(str(mh["DescriptorName"]))
        except Exception:
            continue

    return {
        "pmid": pmid, "title": title, "abstract": abstract,
        "authors": "; ".join(authors[:8]),
        "first_author": authors[0] if authors else "",
        "journal": journal,
        "pub_date": f"{year}-{month}-{day}".strip("-"),
        "year": year, "doi": doi, "pmcid": pmc,
        "pub_types": "; ".join(pub_types), "language": lang,
        "mesh": "; ".join(mesh[:10]),
        "source_db": "PubMed",
        "ai_decision": "", "decision_reason": "", "exclude_reason": "",
        "reviewer1": "", "reviewer2": "", "final_decision": "",
    }


# =============================================================================
# 补充检索：Europe PMC（开放，无需 Key）
# =============================================================================
def search_europepmc(query: str, max_results: int = 100,
                     progress: Callable | None = None) -> dict:
    """Europe PMC 检索，用于补充非 MEDLINE 期刊与预印本。"""
    import urllib.parse
    import urllib.request

    url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?"
           + urllib.parse.urlencode({
               "query": query, "format": "json",
               "pageSize": min(max_results, 1000), "resultType": "core"}))
    strategy = {"database": "Europe PMC", "query_raw": query, "query_executed": query,
                "search_date": datetime.date.today().isoformat()}
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "records": [], "error": f"Europe PMC 请求失败：{e}", "strategy": strategy}

    records = []
    for item in data.get("resultList", {}).get("result", []):
        records.append({
            "pmid": str(item.get("pmid", "")),
            "title": re.sub(r"<[^>]+>", "", str(item.get("title", ""))).strip(),
            "abstract": str(item.get("abstractText", "") or "").strip(),
            "authors": str(item.get("authorString", "") or ""),
            "first_author": str(item.get("authorString", "") or "").split(",")[0].strip(),
            "journal": str(item.get("journalTitle", "") or ""),
            "pub_date": str(item.get("firstPublicationDate", "") or ""),
            "year": str(item.get("pubYear", "") or ""),
            "doi": str(item.get("doi", "") or ""),
            "pmcid": str(item.get("pmcid", "") or ""),
            "pub_types": str(item.get("pubType", "") or ""),
            "language": str(item.get("language", "") or ""),
            "mesh": "",
            "source_db": "Europe PMC",
            "ai_decision": "", "decision_reason": "", "exclude_reason": "",
            "reviewer1": "", "reviewer2": "", "final_decision": "",
        })
    strategy["fetched"] = len(records)
    strategy["total_available"] = int(data.get("hitCount", len(records)))
    if progress:
        progress(1.0, f"Europe PMC 获取 {len(records)} 条")
    return {"ok": True, "records": records, "fetched": len(records),
            "total_available": strategy["total_available"], "strategy": strategy}


# =============================================================================
# 检索策略留痕（PRISMA-S）
# =============================================================================
def prisma_s_record(strategies: list[dict], dedup_stats: dict) -> str:
    """生成符合 PRISMA-S 要求的检索报告文本。"""
    lines = ["### 检索策略（PRISMA-S）\n"]
    for s in strategies:
        lines.append(
            f"- **{s.get('database','')}**：检索日期 {s.get('search_date','')}；"
            f"命中 {s.get('total_available','NA')} 条，实际获取 {s.get('fetched','NA')} 条。"
            f"检索式：`{s.get('query_executed') or s.get('query_raw','')}`"
        )
    lines.append(
        f"\n去重前共 {dedup_stats.get('input',0)} 条记录，"
        f"按 DOI 剔除 {dedup_stats.get('by_doi',0)} 条、"
        f"按题名剔除 {dedup_stats.get('by_title',0)} 条、"
        f"按作者-年份-期刊剔除 {dedup_stats.get('by_meta',0)} 条，"
        f"去重后剩余 {dedup_stats.get('output',0)} 条。"
    )
    return "\n".join(lines)