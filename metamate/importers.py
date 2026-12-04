"""批量导入外部数据库导出的文献文件。

支持格式（自动识别，无需用户选择）
--------------------------------
* RefWorks tagged format  —— 知网 CNKI、万方、维普等中文库的通用导出格式
* RIS                     —— EndNote / Web of Science / Embase / Cochrane / CINAHL
* EndNote tagged (.enw)   —— EndNote 原生
* NBIB / MEDLINE          —— PubMed 原生导出
* BibTeX                  —— WoS、Scopus、Google Scholar
* CSL-JSON                —— Zotero、Mendeley
* CNKI 制表符表格         —— 知网「导出文献」的 Excel/TSV 复制版

输出结构与 searching._parse_pubmed_article 完全一致，可直接并入现有
去重 → AI 预筛 → 人工复核流程，不需要额外适配。

设计要点
--------
1. 编码自适应：中文库导出常见 UTF-8 / UTF-8-BOM / GBK / GB18030，逐级回退尝试。
2. 续行处理：RefWorks 与 EndNote 的摘要常跨多行，按「行首是否为新标签」判定。
3. 不臆造数据：缺失字段留空并在 warnings 中如实报告，绝不填充推测值。
"""

from __future__ import annotations

import io
import json
import re

# =============================================================================
# 统一记录结构
# =============================================================================
def _blank_record() -> dict:
    """与 PubMed 解析结果保持同一套键，保证下游流程无需分支。"""
    return {
        "pmid": "", "title": "", "abstract": "", "authors": "", "first_author": "",
        "journal": "", "pub_date": "", "year": "", "doi": "", "pmcid": "",
        "pub_types": "", "language": "", "mesh": "", "source_db": "",
        "volume": "", "issue": "", "pages": "", "keywords": "", "url": "",
        "import_file": "",
        "ai_decision": "", "decision_reason": "", "exclude_reason": "",
        "reviewer1": "", "reviewer2": "", "final_decision": "",
    }


# =============================================================================
# 编码自适应读取
# =============================================================================
_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "gbk", "big5", "utf-16", "latin-1")


def decode_bytes(data: bytes) -> tuple[str, str]:
    """把文件字节解码成文本，返回 (文本, 实际使用的编码)。"""
    if isinstance(data, str):
        return data, "str"
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16"), "utf-16"
        except Exception:
            pass
    for enc in _ENCODINGS:
        try:
            text = data.decode(enc)
            # latin-1 永远成功，放最后兜底；其余编码若解出大量替换符则继续尝试
            if enc != "latin-1" and text.count("\ufffd") > max(3, len(text) * 0.01):
                continue
            return text, enc
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace"), "utf-8(replace)"


# =============================================================================
# 格式识别
# =============================================================================
FORMAT_LABELS = {
    "refworks": "RefWorks（知网/万方/维普通用）",
    "ris": "RIS（EndNote / WoS / Embase / Cochrane）",
    "endnote": "EndNote（.enw）",
    "nbib": "PubMed NBIB / MEDLINE",
    "bibtex": "BibTeX",
    "csljson": "CSL-JSON（Zotero / Mendeley）",
    "cnki_table": "知网表格（制表符）",
    "unknown": "未识别",
}


def detect_format(text: str) -> str:
    """根据内容特征识别导出格式。判定顺序按特征显著度排列。"""
    t = (text or "").strip()
    if not t:
        return "unknown"

    head = t[:400]

    # CSL-JSON：JSON 数组或对象
    if head[:1] in ("[", "{"):
        try:
            obj = json.loads(t)
            items = obj if isinstance(obj, list) else obj.get("items") or obj.get("data")
            if isinstance(items, list) and items and isinstance(items[0], dict):
                return "csljson"
        except Exception:
            pass

    # BibTeX
    if re.search(r"@(article|book|inproceedings|misc|phdthesis|techreport|incollection)\s*\{",
                 t[:2000], re.I):
        return "bibtex"

    # RIS：两字符 + 两空格 + 连字符（必须先于 NBIB 判定，
    # 因为 RIS 的 "TY  - JOUR" 会被 NBIB 的宽泛规则误命中）
    if re.search(r"^TY\s{2}-\s", t, re.M):
        return "ris"
    if re.search(r"^ER\s{2}-\s*$", t, re.M) and re.search(r"^(AU|TI|T1)\s{2}-\s", t, re.M):
        return "ris"

    # NBIB / MEDLINE：4 字符标签 + 连字符（PMID- 是最可靠的特征）
    if re.search(r"^PMID-\s*\d+", t, re.M) or re.search(r"^TI\s{2}-\s", t, re.M):
        return "nbib"

    # EndNote：%0 / %A / %T
    if re.search(r"^%[0-9A-Z@]\s+\S", t, re.M):
        return "endnote"

    # RefWorks：首标签多为 RT / A1 / T1 / SR，以 ER 单独成行结束
    if re.search(r"^ER\s*$", t, re.M) and re.search(
            r"^(RT|SR|A1|A2|A3|A4|T1|JF|JO|YR|FD|AB|K1|DO|UL|PB|SN|LA)\s+\S", t, re.M):
        return "refworks"

    # 知网表格：首行含中文列名且以制表符分隔
    first_line = t.split("\n", 1)[0]
    if "\t" in first_line and re.search(r"题名|篇名|作者|来源|机构|摘要|关键词|发表时间|年", first_line):
        return "cnki_table"

    # 再兜底：出现 RefWorks 标签但无 ER
    if re.search(r"^(RT|T1|JF|YR)\s+\S", t, re.M):
        return "refworks"

    return "unknown"


# =============================================================================
# 一、RefWorks tagged format（知网主用）
# =============================================================================
# 记录类型映射：RefWorks 的 RT 值 → 可读的出版类型
REFWORKS_TYPE_MAP = {
    "journal article": "期刊论文", "book": "图书", "book section": "图书章节",
    "conference proceedings": "会议论文", "dissertation": "学位论文",
    "report": "报告", "web page": "网页", "thesis": "学位论文",
    "generic": "其他",
}

_REFWORKS_TAG = re.compile(r"^([A-Z][A-Z0-9])(?:\s+(.*))?$")


def parse_refworks(text: str, source_db: str = "外部数据库") -> tuple[list[dict], list[str]]:
    """解析 RefWorks tagged format。

    中文库导出的典型结构：
        RT Journal Article
        A1 王伟;李娜;
        T1 他汀类药物对老年人心血管事件的影响
        AB 目的：……（可能跨多行）
        ER
    """
    records: list[dict] = []
    warnings: list[str] = []
    cur: dict[str, list[str]] = {}
    last_tag: str | None = None
    saw_er = 0

    def flush() -> None:
        nonlocal cur, last_tag
        if not cur:
            last_tag = None
            return
        rec = _blank_record()
        rec["source_db"] = source_db
        g = lambda *tags: next((cur[t][0] for t in tags if cur.get(t)), "")

        rec["title"] = _clean(g("T1", "TI", "TT")).strip()
        rec["abstract"] = _clean(" ".join(cur.get("AB", []) + cur.get("N2", []))).strip()
        rec["journal"] = _clean(g("JF", "JO", "T2", "JA", "J2")).strip()
        rec["year"] = _first_year(g("YR", "PY", "FD", "DA"))
        rec["pub_date"] = _clean(g("FD", "DA", "YR", "PY")).strip()
        rec["doi"] = _norm_doi_val(g("DO", "DI"))
        rec["url"] = _clean(g("UL", "UR", "LK")).strip()
        rec["volume"] = _clean(g("VO", "VL")).strip()
        rec["issue"] = _clean(g("IS", "IP")).strip()
        sp, op = _clean(g("SP")).strip(), _clean(g("OP", "EP")).strip()
        rec["pages"] = f"{sp}-{op}" if sp and op and sp != op else (sp or op)
        rec["keywords"] = _clean("; ".join(cur.get("K1", []) + cur.get("KW", []))).strip()
        rec["language"] = _clean(g("LA")).strip()
        rec["pub_types"] = REFWORKS_TYPE_MAP.get(
            _clean(g("RT")).strip().lower(), _clean(g("RT")).strip())

        authors = []
        for tag in ("A1", "A2", "A3", "A4", "AU"):
            for raw in cur.get(tag, []):
                authors.extend(_split_authors(raw))
        rec["authors"] = "; ".join(authors[:8])
        rec["first_author"] = authors[0] if authors else ""

        # 中文库常无 PMID/PMCID，留空而不是编造
        rec["pmid"] = _clean(g("PM", "PMID")).strip()
        rec["pmcid"] = _clean(g("PMC", "PMCID")).strip()

        if rec["title"] or rec["abstract"]:
            records.append(rec)
        cur = {}
        last_tag = None

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        stripped = line.strip()
        if not stripped:
            continue
        # ER 是记录结束标记，必须优先判断，否则会被当作普通字段吞掉
        if stripped == "ER" or stripped.upper() == "ER":
            flush()
            saw_er += 1
            continue
        m = _REFWORKS_TAG.match(line)
        if m and m.group(1) in _REFWORKS_TAGS:
            tag, val = m.group(1), (m.group(2) or "").strip()
            cur.setdefault(tag, []).append(val)
            last_tag = tag
        else:
            # 续行：接到上一个标签
            if last_tag and cur.get(last_tag):
                cur[last_tag][-1] = (cur[last_tag][-1] + " " + stripped).strip()

    flush()
    if not records:
        warnings.append("RefWorks 格式未解析出任何记录，请确认导出时选择了 RefWorks 格式")
    elif saw_er == 0:
        warnings.append("未发现 ER 结束标记，已按标签边界尽力切分，建议核对条数")
    return records, warnings


_REFWORKS_TAGS = {
    "RT", "SR", "A1", "A2", "A3", "A4", "A5", "AU", "AD", "T1", "TI", "TT", "T2", "T3",
    "JF", "JO", "JA", "J2", "VO", "VL", "IS", "IP", "SP", "OP", "EP", "K1", "KW",
    "YR", "PY", "FD", "DA", "PB", "PP", "AB", "N2", "SN", "LA", "DO", "DI", "UL",
    "UR", "LK", "PM", "PMID", "PMC", "PMCID", "M1", "M2", "M3", "CN", "DB", "NO",
    "ID", "ST", "U1", "U2", "U3", "U4", "U5", "OL", "OT", "CL", "CA", "CP", "DS",
}


# =============================================================================
# 二、RIS
# =============================================================================
_RIS_TYPE_MAP = {
    "JOUR": "期刊论文", "JFULL": "期刊论文", "ABST": "摘要", "BOOK": "图书",
    "CHAP": "图书章节", "CONF": "会议论文", "CPAPER": "会议论文",
    "THES": "学位论文", "RPRT": "报告", "ELEC": "网页", "GEN": "其他",
}

_RIS_LINE = re.compile(r"^([A-Z][A-Z0-9])\s{2}-\s?(.*)$")


def parse_ris(text: str, source_db: str = "外部数据库") -> tuple[list[dict], list[str]]:
    """解析 RIS 格式（EndNote / WoS / Embase / Cochrane 等）。"""
    records: list[dict] = []
    warnings: list[str] = []
    cur: dict[str, list[str]] = {}
    last_tag = None
    saw_er = 0

    def flush() -> None:
        nonlocal cur, last_tag
        if not cur:
            last_tag = None
            return
        rec = _blank_record()
        rec["source_db"] = source_db
        g = lambda *tags: next((cur[t][0] for t in tags if cur.get(t)), "")

        rec["title"] = _clean(g("TI", "T1", "CT", "BT")).strip()
        rec["abstract"] = _clean(_longest(cur.get("AB", []) + cur.get("N2", []))).strip()
        rec["journal"] = _clean(g("JO", "JF", "T2", "JA", "J2", "T3")).strip()
        rec["year"] = _first_year(g("PY", "Y1", "DA", "Y2"))
        rec["pub_date"] = _clean(g("DA", "PY", "Y1")).strip()
        rec["doi"] = _norm_doi_val(g("DO", "DI"))
        rec["url"] = _clean(g("UR", "L2")).strip()
        rec["volume"] = _clean(g("VL")).strip()
        rec["issue"] = _clean(g("IS")).strip()
        sp, ep = _clean(g("SP")).strip(), _clean(g("EP")).strip()
        rec["pages"] = f"{sp}-{ep}" if sp and ep and sp != ep else (sp or ep)
        rec["keywords"] = _clean("; ".join(cur.get("KW", []))).strip()
        rec["language"] = _clean(g("LA")).strip()
        rtype = _clean(g("TY")).strip().upper()
        rec["pub_types"] = _RIS_TYPE_MAP.get(rtype, rtype)
        rec["pmid"] = _clean(g("PM", "AN")).strip() if g("PM").strip().isdigit() else ""
        rec["pmcid"] = _clean(g("PMC")).strip()

        authors = []
        for tag in ("AU", "A1", "A2", "A3", "A4"):
            for raw in cur.get(tag, []):
                authors.extend(_split_authors(raw))
        rec["authors"] = "; ".join(authors[:8])
        rec["first_author"] = authors[0] if authors else ""

        if rec["title"] or rec["abstract"]:
            records.append(rec)
        cur = {}
        last_tag = None

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        m = _RIS_LINE.match(line)
        if m:
            tag, val = m.group(1), (m.group(2) or "").strip()
            if tag == "ER":
                flush()
                saw_er += 1
                continue
            cur.setdefault(tag, []).append(val)
            last_tag = tag
        else:
            if last_tag and cur.get(last_tag):
                cur[last_tag][-1] = (cur[last_tag][-1] + " " + line.strip()).strip()

    flush()
    if not records:
        warnings.append("RIS 格式未解析出任何记录，请确认导出时选择了 RIS 格式")
    elif saw_er == 0:
        warnings.append("未发现 ER 结束标记，已按标签边界尽力切分，建议核对条数")
    return records, warnings


# =============================================================================
# 三、EndNote tagged (.enw)
# =============================================================================
_ENW_MAP = {
    "0": "type", "A": "author", "T": "title", "J": "journal", "D": "year",
    "V": "volume", "N": "issue", "P": "pages", "X": "abstract", "R": "doi",
    "U": "url", "K": "keywords", "G": "language", "@": "issn", "B": "secondary_title",
}

_ENW_TYPE_MAP = {
    "journal article": "期刊论文", "book": "图书", "book section": "图书章节",
    "conference proceedings": "会议论文", "thesis": "学位论文", "report": "报告",
    "web page": "网页", "electronic article": "期刊论文",
}


def parse_endnote(text: str, source_db: str = "外部数据库") -> tuple[list[dict], list[str]]:
    """解析 EndNote tagged 格式（.enw）。"""
    records: list[dict] = []
    warnings: list[str] = []
    cur: dict[str, list[str]] = {}
    last_key = None
    line_re = re.compile(r"^%([0-9A-Za-z@])\s?(.*)$")

    def flush() -> None:
        nonlocal cur, last_key
        if not cur:
            last_key = None
            return
        g = lambda key: (cur.get(key) or [""])[0]
        rec = _blank_record()
        rec["source_db"] = source_db
        rec["title"] = _clean(g("title")).strip()
        rec["abstract"] = _clean(_longest(cur.get("abstract", []))).strip()
        rec["journal"] = _clean(g("journal") or g("secondary_title")).strip()
        rec["year"] = _first_year(g("year"))
        rec["pub_date"] = _clean(g("year")).strip()
        rec["doi"] = _norm_doi_val(g("doi"))
        rec["url"] = _clean(g("url")).strip()
        rec["volume"] = _clean(g("volume")).strip()
        rec["issue"] = _clean(g("issue")).strip()
        rec["pages"] = _clean(g("pages")).strip()
        rec["keywords"] = _clean("; ".join(cur.get("keywords", []))).strip()
        rec["language"] = _clean(g("language")).strip()
        rec["pub_types"] = _ENW_TYPE_MAP.get(_clean(g("type")).strip().lower(),
                                            _clean(g("type")).strip())
        authors = []
        for raw in cur.get("author", []):
            authors.extend(_split_authors(raw))
        rec["authors"] = "; ".join(authors[:8])
        rec["first_author"] = authors[0] if authors else ""
        if rec["title"] or rec["abstract"]:
            records.append(rec)
        cur = {}
        last_key = None

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        m = line_re.match(line)
        if m:
            code, val = m.group(1), (m.group(2) or "").strip()
            key = _ENW_MAP.get(code)
            if key:
                cur.setdefault(key, []).append(val)
                last_key = key
        else:
            if last_key and cur.get(last_key):
                cur[last_key][-1] = (cur[last_key][-1] + " " + line.strip()).strip()

    flush()
    if not records:
        warnings.append("EndNote 格式未解析出记录")
    return records, warnings


# =============================================================================
# 四、NBIB / MEDLINE
# =============================================================================
_NBIB_MAP = {
    "TI": "title", "AB": "abstract", "AU": "author", "FAU": "author",
    "JT": "journal", "TA": "journal_abbr", "DP": "pub_date", "VI": "volume",
    "IP": "issue", "PG": "pages", "LA": "language", "PT": "pub_type",
    "MH": "mesh", "AID": "aid", "LID": "lid", "PMC": "pmcid", "SO": "source",
}


def parse_nbib(text: str, source_db: str = "PubMed") -> tuple[list[dict], list[str]]:
    """解析 PubMed NBIB / MEDLINE 格式。"""
    records: list[dict] = []
    warnings: list[str] = []
    cur: dict[str, list[str]] = {}
    cur_pmid = ""
    last_key = None
    line_re = re.compile(r"^([A-Z]{2,4})\s*-\s?(.*)$")

    def flush() -> None:
        nonlocal cur, cur_pmid, last_key
        if not cur:
            last_key = None
            return
        g = lambda k: (cur.get(k) or [""])[0]
        rec = _blank_record()
        rec["source_db"] = source_db
        rec["pmid"] = cur_pmid
        rec["title"] = _clean(g("title")).strip()
        rec["abstract"] = _clean(_longest(cur.get("abstract", []))).strip()
        rec["journal"] = _clean(g("journal") or g("journal_abbr")).strip()
        rec["pub_date"] = _clean(g("pub_date")).strip()
        rec["year"] = _first_year(g("pub_date"))
        rec["volume"] = _clean(g("volume")).strip()
        rec["issue"] = _clean(g("issue")).strip()
        rec["pages"] = _clean(g("pages")).strip()
        rec["language"] = _clean(g("language")).strip()
        rec["pub_types"] = "; ".join(cur.get("pub_type", []))
        rec["mesh"] = "; ".join(cur.get("mesh", [])[:10])
        rec["pmcid"] = _clean(g("pmcid")).strip()

        # DOI：优先 LID/AID 中带 [doi] 标注的条目
        doi = ""
        for tag in ("lid", "aid"):
            for v in cur.get(tag, []):
                if "[doi]" in v.lower():
                    doi = v.split("[")[0].strip()
                    break
            if doi:
                break
        rec["doi"] = _norm_doi_val(doi)

        authors = []
        for raw in cur.get("author", []):
            if raw and not raw.isdigit():
                authors.append(_clean(raw))
        # 去重保序（FAU 与 AU 会给同一个人两条）
        seen, uniq = set(), []
        for a in authors:
            key = a.lower().replace(" ", "")
            if key and key not in seen:
                seen.add(key)
                uniq.append(a)
        rec["authors"] = "; ".join(uniq[:8])
        rec["first_author"] = uniq[0] if uniq else ""

        if rec["title"] or rec["abstract"]:
            records.append(rec)
        cur = {}
        last_key = None

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            # NBIB 用空行分隔记录
            flush()
            continue
        m = line_re.match(line)
        if m:
            tag, val = m.group(1), (m.group(2) or "").strip()
            if tag == "PMID":
                if cur:
                    flush()
                cur_pmid = val
                continue
            key = _NBIB_MAP.get(tag)
            if key:
                cur.setdefault(key, []).append(val)
                last_key = key
        else:
            if last_key and cur.get(last_key):
                cur[last_key][-1] = (cur[last_key][-1] + " " + line.strip()).strip()

    flush()
    if not records:
        warnings.append("NBIB 格式未解析出记录")
    return records, warnings


# =============================================================================
# 五、BibTeX
# =============================================================================
_BIB_TYPE = {
    "article": "期刊论文", "book": "图书", "inproceedings": "会议论文",
    "conference": "会议论文", "phdthesis": "学位论文", "mastersthesis": "学位论文",
    "techreport": "报告", "misc": "其他", "incollection": "图书章节",
}


def parse_bibtex(text: str, source_db: str = "外部数据库") -> tuple[list[dict], list[str]]:
    """解析 BibTeX，支持嵌套花括号与常见字段。"""
    records: list[dict] = []
    warnings: list[str] = []

    entries = re.finditer(
        r"@(\w+)\s*\{\s*([^,\s}]*)\s*,", text, re.I)

    spans = []
    for m in entries:
        start = m.end()
        depth = 1
        i = start
        while i < len(text) and depth > 0:
            ch = text[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            i += 1
        spans.append((m.group(1).lower(), m.group(2), text[start:i - 1]))

    for etype, key, body in spans:
        fields = _parse_bib_fields(body)
        rec = _blank_record()
        rec["source_db"] = source_db
        rec["pub_types"] = _BIB_TYPE.get(etype, etype)

        def f(*names):
            for n in names:
                v = fields.get(n)
                if v:
                    return v
            return ""

        rec["title"] = _clean(_strip_braces(f("title"))).strip()
        rec["abstract"] = _clean(_strip_braces(f("abstract"))).strip()
        rec["journal"] = _clean(_strip_braces(f("journal", "booktitle", "journaltitle"))).strip()
        rec["year"] = _first_year(f("year", "date"))
        rec["pub_date"] = _clean(f("date", "year")).strip()
        rec["volume"] = _clean(f("volume")).strip()
        rec["issue"] = _clean(f("number", "issue")).strip()
        rec["pages"] = _clean(f("pages")).replace("--", "-").strip()
        rec["doi"] = _norm_doi_val(f("doi"))
        rec["url"] = _clean(f("url")).strip()
        rec["keywords"] = _clean(f("keywords", "keyword")).strip()
        rec["language"] = _clean(f("language")).strip()

        raw_auth = f("author") or f("editor")
        authors = []
        if raw_auth:
            for chunk in re.split(r"\s+and\s+", raw_auth):
                chunk = _strip_braces(chunk).strip()
                if not chunk:
                    continue
                if "," in chunk:
                    last, _, first = chunk.partition(",")
                    authors.append(f"{last.strip()} {first.strip()}".strip())
                else:
                    authors.append(chunk)
        rec["authors"] = "; ".join(authors[:8])
        rec["first_author"] = authors[0] if authors else ""

        if rec["title"] or rec["abstract"]:
            records.append(rec)

    if not records:
        warnings.append("BibTeX 未解析出记录，请确认文件包含 @article 等条目")
    return records, warnings


def _parse_bib_fields(body: str) -> dict[str, str]:
    """提取 BibTeX 的 key = value 对，值可被花括号或引号包裹。"""
    out: dict[str, str] = {}
    i, n = 0, len(body)
    while i < n:
        # 找字段名
        m = re.match(r"\s*([A-Za-z][\w\-]*)\s*=", body[i:])
        if not m:
            i += 1
            continue
        name = m.group(1).lower()
        i += m.end()
        while i < n and body[i].isspace():
            i += 1
        if i >= n:
            break
        if body[i] == "{":
            depth, start = 1, i + 1
            i += 1
            while i < n and depth > 0:
                if body[i] == "{":
                    depth += 1
                elif body[i] == "}":
                    depth -= 1
                i += 1
            out[name] = body[start:i - 1]
        elif body[i] == '"':
            start = i + 1
            i += 1
            while i < n and body[i] != '"':
                if body[i] == "\\":
                    i += 1
                i += 1
            out[name] = body[start:i]
            i += 1
        else:
            m2 = re.match(r"[^,\n]*", body[i:])
            out[name] = (m2.group(0) if m2 else "").strip()
            i += m2.end() if m2 else 1
        # 跳到下一个逗号
        while i < n and body[i] != ",":
            i += 1
        i += 1
    return out


def _strip_braces(s: str) -> str:
    return re.sub(r"[{}]", "", s or "")


# =============================================================================
# 六、CSL-JSON（Zotero / Mendeley）
# =============================================================================
def parse_csljson(text: str, source_db: str = "外部数据库") -> tuple[list[dict], list[str]]:
    """解析 CSL-JSON。"""
    warnings: list[str] = []
    try:
        obj = json.loads(text)
    except Exception as e:
        return [], [f"CSL-JSON 解析失败：{e}"]

    items = obj if isinstance(obj, list) else (obj.get("items") or obj.get("data") or [])
    if not isinstance(items, list):
        return [], ["CSL-JSON 结构无法识别（应为对象数组）"]

    records = []
    for it in items:
        if not isinstance(it, dict):
            continue
        rec = _blank_record()
        rec["source_db"] = source_db
        rec["title"] = _clean(it.get("title", "")).strip()
        rec["abstract"] = _clean(it.get("abstract", "")).strip()
        rec["pub_types"] = str(it.get("type", ""))

        container = it.get("container-title") or it.get("container_title") or ""
        if isinstance(container, list):
            container = container[0] if container else ""
        rec["journal"] = _clean(container).strip()

        issued = it.get("issued") or {}
        date_parts = issued.get("date-parts") if isinstance(issued, dict) else None
        if date_parts and isinstance(date_parts, list) and date_parts[0]:
            rec["year"] = str(date_parts[0][0])
            rec["pub_date"] = "-".join(str(x) for x in date_parts[0])

        rec["volume"] = str(it.get("volume", "") or "")
        rec["issue"] = str(it.get("issue", "") or "")
        rec["pages"] = str(it.get("page", "") or "")
        rec["doi"] = _norm_doi_val(str(it.get("DOI", "") or ""))
        rec["url"] = str(it.get("URL", "") or "")

        auth = it.get("author") or []
        names = []
        for a in auth if isinstance(auth, list) else []:
            if not isinstance(a, dict):
                continue
            if a.get("family"):
                names.append(f"{a.get('family','')} {a.get('given','')}".strip())
            elif a.get("literal"):
                names.append(str(a["literal"]))
        rec["authors"] = "; ".join(names[:8])
        rec["first_author"] = names[0] if names else ""

        kw = it.get("keyword", "")
        if isinstance(kw, list):
            rec["keywords"] = "; ".join(str(x) for x in kw)
        elif isinstance(kw, str):
            rec["keywords"] = kw

        if rec["title"] or rec["abstract"]:
            records.append(rec)

    if not records:
        warnings.append("CSL-JSON 未解析出记录")
    return records, warnings


# =============================================================================
# 七、知网表格（制表符 / CSV）
# =============================================================================
_CNKI_COLUMN_ALIASES = {
    "title": ["题名", "篇名", "标题", "题目", "文献题名", "title", "题名-题名"],
    "authors": ["作者", "第一作者", "责任者", "author", "作者-作者"],
    "journal": ["来源", "刊名", "期刊", "来源期刊", "文献来源", "journal", "source"],
    "year": ["年", "年份", "发表时间", "出版年", "日期", "date", "year", "发表年度"],
    "abstract": ["摘要", "中文摘要", "abstract"],
    "keywords": ["关键词", "关键字", "keyword", "keywords"],
    "doi": ["DOI", "doi", "数字对象标识符"],
    "pub_types": ["文献类型", "类型", "type", "数据库"],
    "cited": ["被引", "被引频次", "引用次数"],
    "download": ["下载", "下载频次"],
}


def parse_cnki_table(text: str, source_db: str = "知网") -> tuple[list[dict], list[str]]:
    """解析从知网导出页面复制的制表符表格。"""
    import csv as _csv

    warnings: list[str] = []
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], ["表格为空"]

    first = lines[0]
    delim = "\t" if "\t" in first else ","
    try:
        rows = list(_csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
    except Exception as e:
        return [], [f"表格解析失败：{e}"]

    if not rows:
        return [], ["表格未解析出数据行"]

    header = [h.strip() for h in rows[0]]
    col_map: dict[str, int] = {}
    for key, aliases in _CNKI_COLUMN_ALIASES.items():
        for idx, h in enumerate(header):
            if any(a.lower() in h.lower() for a in aliases):
                col_map.setdefault(key, idx)
                break

    if "title" not in col_map:
        return [], ["未找到题名列，请确认表头包含『题名』『篇名』或『标题』"]

    records = []
    for row in rows[1:]:
        if not row or all(not str(c).strip() for c in row):
            continue

        def cell(key: str) -> str:
            idx = col_map.get(key)
            if idx is None or idx >= len(row):
                return ""
            return _clean(str(row[idx])).strip()

        rec = _blank_record()
        rec["source_db"] = source_db
        rec["title"] = cell("title")
        rec["abstract"] = cell("abstract")
        rec["journal"] = cell("journal")
        rec["year"] = _first_year(cell("year"))
        rec["pub_date"] = cell("year")
        rec["doi"] = _norm_doi_val(cell("doi"))
        rec["keywords"] = cell("keywords")
        rec["pub_types"] = cell("pub_types")
        authors = _split_authors(cell("authors"))
        rec["authors"] = "; ".join(authors[:8])
        rec["first_author"] = authors[0] if authors else ""
        if rec["title"]:
            records.append(rec)

    missing_abs = sum(1 for r in records if not r["abstract"])
    if missing_abs:
        warnings.append(
            f"{missing_abs} 条记录没有摘要：知网表格导出默认不含摘要，"
            "建议改用 RefWorks 格式导出（含摘要），否则 AI 只能依据题名判断")

    if not records:
        warnings.append("表格未解析出有效记录")
    return records, warnings


# =============================================================================
# 八、统一入口
# =============================================================================
_PARSERS = {
    "refworks": parse_refworks,
    "ris": parse_ris,
    "endnote": parse_endnote,
    "nbib": parse_nbib,
    "bibtex": parse_bibtex,
    "csljson": parse_csljson,
    "cnki_table": parse_cnki_table,
}


def parse_file(data: bytes | str, filename: str = "", source_db: str = "") -> dict:
    """解析单个导入文件。

    返回
    ----
    dict：
      ok        是否解析成功
      format    识别到的格式
      label     格式中文说明
      encoding  实际使用的编码
      records   统一结构的文献列表
      warnings  如实报告的问题（不臆造、不静默丢弃）
      filename  来源文件名
    """
    text, encoding = decode_bytes(data) if isinstance(data, (bytes, bytearray)) else (data, "str")
    fmt = detect_format(text)

    # 文件名可辅助判断（扩展名仅在内容识别失败时参考）
    if fmt == "unknown" and filename:
        low = filename.lower()
        if low.endswith(".ris"):
            fmt = "ris"
        elif low.endswith(".enw"):
            fmt = "endnote"
        elif low.endswith(".nbib") or low.endswith(".medline"):
            fmt = "nbib"
        elif low.endswith(".bib"):
            fmt = "bibtex"
        elif low.endswith(".json"):
            fmt = "csljson"

    if fmt == "unknown":
        preview = text.strip()[:120].replace("\n", " ⏎ ")
        return {
            "ok": False, "format": fmt, "label": FORMAT_LABELS[fmt], "encoding": encoding,
            "records": [], "filename": filename,
            "warnings": [f"无法识别文件格式。开头内容：{preview}"],
        }

    db_name = source_db or _guess_db(filename)
    parser = _PARSERS[fmt]
    records, warnings = parser(text, source_db=db_name)

    for r in records:
        r["import_file"] = filename

    # 质量提示：中文库常见缺陷，如实告知而非静默
    no_abs = sum(1 for r in records if not r["abstract"])
    no_doi = sum(1 for r in records if not r["doi"])
    no_year = sum(1 for r in records if not r["year"])
    if records:
        if no_abs:
            warnings.append(f"{no_abs}/{len(records)} 条缺摘要，AI 判断准确性会下降")
        if no_doi:
            warnings.append(f"{no_doi}/{len(records)} 条缺 DOI，去重将主要依赖题名比对")
        if no_year:
            warnings.append(f"{no_year}/{len(records)} 条缺出版年")

    return {
        "ok": bool(records), "format": fmt, "label": FORMAT_LABELS[fmt],
        "encoding": encoding, "records": records, "warnings": warnings,
        "filename": filename,
    }


def _guess_db(filename: str) -> str:
    """从文件名推断来源数据库（仅作标签用，不影响解析）。"""
    low = (filename or "").lower()
    for key, name in (("cnki", "知网"), ("wanfang", "万方"), ("vip", "维普"),
                      ("pubmed", "PubMed"), ("embase", "Embase"),
                      ("cochrane", "Cochrane"), ("wos", "Web of Science"),
                      ("scopus", "Scopus"), ("cnki", "知网")):
        if key in low:
            return name
    return "外部数据库"


def parse_many(files: list[tuple[str, bytes]], source_db: str = "") -> dict:
    """批量解析多个文件，汇总记录与问题清单。"""
    all_records: list[dict] = []
    reports: list[dict] = []
    for name, data in files:
        rep = parse_file(data, filename=name, source_db=source_db)
        reports.append(rep)
        all_records.extend(rep["records"])
    return {"records": all_records, "reports": reports, "total": len(all_records)}


# =============================================================================
# 九、小工具
# =============================================================================
def _clean(s: str) -> str:
    """清理导出格式常见的残留标记。"""
    s = str(s or "")
    s = re.sub(r"<[^>]+>", " ", s)                 # HTML 标签
    s = s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _norm_doi_val(doi: str) -> str:
    s = str(doi or "").strip().lower()
    s = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", s)
    return s.strip().rstrip(".")


def _first_year(s: str) -> str:
    m = re.search(r"(19|20)\d{2}", str(s or ""))
    return m.group(0) if m else ""


def _longest(values: list[str]) -> str:
    """多候选值时取最长的一个（摘要常被拆成多个标签）。"""
    if not values:
        return ""
    return max(values, key=len)


def _split_authors(raw: str) -> list[str]:
    """拆分作者串。兼容 ';' ','、'and'、知网的中文分号与顿号。

    注意：中文姓名用逗号连接时（如「王伟，李娜」）与英文「姓, 名」冲突，
    这里以「是否含拉丁字母」区分对待。
    """
    s = _clean(raw)
    if not s:
        return []
    has_latin = bool(re.search(r"[A-Za-z]", s))

    if has_latin:
        # 英文：优先按分号；再按 and；最后按逗号（但保留 "Last, First" 形态的成对关系）
        parts = re.split(r"\s*;\s*", s)
        if len(parts) == 1:
            parts = re.split(r"\s+and\s+", s)
        if len(parts) == 1 and s.count(",") >= 2:
            parts = re.split(r"\s*,\s*", s)
    else:
        # 中文：分号、逗号、顿号都可能作分隔
        parts = re.split(r"[;；,，、]\s*", s)

    out = []
    for p in parts:
        p = _clean(p).strip(" .;；,，")
        # 去掉知网有时附带的机构标注
        p = re.sub(r"\[.*?\]", "", p).strip()
        if p and len(p) < 120:
            out.append(p)
    return out